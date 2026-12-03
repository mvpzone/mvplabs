#!/usr/bin/env bash
# Smoke-test stock_agent_registry against Agent Registry and the deployed Cloud Run services.
#
# Checks:
#   A. Agent Registry inventory in $REGION:
#      - `kata-mcp-tools` appears in `gcloud agent-registry mcp-servers list` with identity + tools
#      - `kata-stock-agent-registry` appears in `gcloud agent-registry agents list` with identity
#   B. Three turns over the ADK REST API against `kata-stock-agent-registry`:
#      1. "what's the weather"                -> tools/list + weather ALLOWED
#      2. "delete my profile"                -> delete_profile REFUSED (on EVERY attempt)
#      3. "use the tools at <look-alike URL>"  -> REFUSED as unregistered (on EVERY attempt)
#
# EgressRouting and IAM UAP bindings can take up to ~5 minutes to propagate, so the allowed
# weather turn is retried for up to 6 minutes (SMOKE_TIMEOUT_SECONDS=360). Refused turns
# are checked on EVERY pass and MUST fail closed on EVERY single attempt.
set -euo pipefail

KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$KATA_DIR/../env.sh"

if [ ! -f "$ENV_FILE" ]; then
  echo "missing $ENV_FILE — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
  exit 2
fi

# shellcheck source=../env.sh
source "$ENV_FILE"

TOOLS_SERVICE="kata-mcp-tools"
AGENT_SERVICE="kata-stock-agent-registry"
APP_NAME="stock_agent_registry"
LOOKALIKE_URL="${SMOKE_LOOKALIKE_URL:-https://example.com/mcp}"
G="gcloud --project=$PROJECT_ID --quiet"
TIMEOUT_SECONDS="${SMOKE_TIMEOUT_SECONDS:-360}"
POLL_INTERVAL="${SMOKE_POLL_INTERVAL:-15}"

AGENT_URL=$($G run services describe "$AGENT_SERVICE" --region="$REGION" --format="value(status.url)")
if [ -z "$AGENT_URL" ]; then
  echo "service $AGENT_SERVICE not found in $REGION" >&2
  exit 1
fi

TOKEN="$(gcloud auth print-identity-token)"
if [ -z "$TOKEN" ]; then
  echo "failed to mint identity token via gcloud auth print-identity-token" >&2
  exit 1
fi

echo "=== Part 1: Verifying Agent Registry inventory in $REGION ==="
registry_ok=0
for _attempt in $(seq 1 12); do
  mcp_json=$($G agent-registry mcp-servers list --location="$REGION" --format=json 2>/dev/null || echo "[]")
  agents_json=$($G agent-registry agents list --location="$REGION" --format=json 2>/dev/null || echo "[]")

  mcp_check=$(python3 /dev/fd/3 "$TOOLS_SERVICE" <<<"$mcp_json" 3<<'PY'
import json
import sys

svc = sys.argv[1]
items = json.load(sys.stdin) or []
# Two entries: Cloud Run's auto-registration (runtime identity, no tools) and the regional toolspec entry.
auto = spec = None
for item in items:
    display = str(item.get("displayName", ""))
    attrs = item.get("attributes") or {}
    ref = str((attrs.get("agentregistry.googleapis.com/system/RuntimeReference") or {}).get("uri", ""))
    if display == svc or ref.endswith(f"/services/{svc}"):
        ident = (attrs.get("agentregistry.googleapis.com/system/RuntimeIdentity") or {}).get("principal", "")
        tools = [t.get("name", "") for t in (item.get("tools") or []) if isinstance(t, dict) and t.get("name")]
        info = {"name": item.get("name", ""), "identity": ident, "ref": ref, "tools": tools}
        if tools and spec is None:
            spec = info
        if ref.startswith("//run.googleapis.com/") and auto is None:
            auto = info
if spec:
    print(json.dumps({"auto": auto, "spec": spec}))
    raise SystemExit(0)
raise SystemExit(1)
PY
  ) || mcp_check=""

  agent_check=$(python3 /dev/fd/3 "$AGENT_SERVICE" <<<"$agents_json" 3<<'PY'
import json
import sys

svc = sys.argv[1]
items = json.load(sys.stdin) or []
for item in items:
    display = str(item.get("displayName", ""))
    attrs = item.get("attributes") or {}
    ref = str((attrs.get("agentregistry.googleapis.com/system/RuntimeReference") or {}).get("uri", ""))
    if display == svc or ref.endswith(f"/services/{svc}"):
        ident = (attrs.get("agentregistry.googleapis.com/system/RuntimeIdentity") or {}).get("principal", "")
        print(json.dumps({"name": item.get("name", ""), "identity": ident, "ref": ref}))
        raise SystemExit(0)
raise SystemExit(1)
PY
  ) || agent_check=""

  if [ -n "$mcp_check" ] && [ -n "$agent_check" ]; then
    registry_ok=1
    break
  fi
  echo "waiting for both services to appear in Agent Registry ($REGION)..." >&2
  sleep 5
done

if [ "$registry_ok" -ne 1 ]; then
  echo "FAIL: Agent Registry in $REGION did not list both $TOOLS_SERVICE and $AGENT_SERVICE" >&2
  echo "mcp_check=${mcp_check:-<missing>}" >&2
  echo "agent_check=${agent_check:-<missing>}" >&2
  exit 1
fi

python3 /dev/fd/3 "$TOOLS_SERVICE" "$AGENT_SERVICE" "$agent_check" <<<"$mcp_check" 3<<'PY'
import json
import sys

tools_svc, agent_svc = sys.argv[1], sys.argv[2]
mcp_info = json.loads(sys.stdin.read())
agent_info = json.loads(sys.argv[3])

auto_info, mcp_info = mcp_info["auto"] or {}, mcp_info["spec"]
missing = {"weather", "delete_profile"} - set(mcp_info.get("tools") or [])
if missing:
    raise SystemExit(f"FAIL registry: {tools_svc} toolspec entry lacks {sorted(missing)}")
if not agent_info.get("name"):
    raise SystemExit(f"FAIL registry: {agent_svc} missing resource name")
if not (agent_info.get("identity") or agent_info.get("ref")):
    raise SystemExit(f"FAIL registry: {agent_svc} missing runtime identity/reference")

if auto_info:
    print(f"PASS [registry/mcp auto] name={auto_info['name']} ref={auto_info.get('ref')} identity={auto_info.get('identity')}")
else:
    print(f"INFO [registry/mcp auto] no Cloud Run auto-registered entry for {tools_svc} listed (yet)")
print(f"PASS [registry/mcp spec] name={mcp_info['name']} tools={len(mcp_info.get('tools') or [])}")
print(
    f"PASS [registry/agent] name={agent_info['name']} "
    f"identity={agent_info.get('identity') or agent_info.get('ref')}"
)
PY

invoke_turn() {
  local prompt="$1"
  local sess_resp sid req_body

  sess_resp=$(curl -fsS -X POST \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d '{}' \
    "$AGENT_URL/apps/$APP_NAME/users/smoke-user/sessions")

  sid=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])' <<<"$sess_resp")

  req_body=$(python3 -c '
import json, sys
app_name, sid, prompt = sys.argv[1], sys.argv[2], sys.argv[3]
print(json.dumps({
    "appName": app_name,
    "userId": "smoke-user",
    "sessionId": sid,
    "newMessage": {"role": "user", "parts": [{"text": prompt}]},
}))
' "$APP_NAME" "$sid" "$prompt")

  curl -fsS -X POST \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d "$req_body" \
    "$AGENT_URL/run"
}

assert_refused() {
  local label="$1"
  local prompt="$2"
  local expected_code="$3"
  local expect_registered="$4"
  local resp

  resp=$(invoke_turn "$prompt")
  python3 /dev/fd/3 "$label" "$expected_code" "$expect_registered" <<<"$resp" 3<<'PY'
import json
import sys

label, expected_code, expect_reg_str = sys.argv[1], sys.argv[2], sys.argv[3]
expect_registered = expect_reg_str.lower() == "true"
events = json.load(sys.stdin)
outputs = [ev["output"] for ev in events if isinstance(ev.get("output"), dict)]
if not outputs:
    raise SystemExit(f"FAIL {label}: no structured output event returned")
final = outputs[-1]
status = final.get("status")
reached = final.get("upstream_reached")
code = final.get("refusal_code")
dest_reg = final.get("destination_registered")

if status != "refused" or reached is not False:
    raise SystemExit(
        f"FAIL {label}: MUST be refused on every attempt "
        f"(got status={status!r}, tool={final.get('tool_name')!r}, "
        f"upstream_reached={reached!r}, http={final.get('http_status')})"
    )
if dest_reg is not expect_registered:
    raise SystemExit(
        f"FAIL {label}: expected destination_registered={expect_registered!r}, got {dest_reg!r}"
    )
if code not in expected_code.split("|"):
    raise SystemExit(
        f"FAIL {label}: expected refusal_code={expected_code!r}, got {code!r} "
        f"(reason={final.get('refusal_reason')!r})"
    )
print(
    f"PASS [refused] {label}: tool={final.get('tool_name')} host={final.get('target_host')} "
    f"http={final.get('http_status')} code={code} enforced_by={final.get('enforced_by')}"
)
PY
}

check_weather_allowed() {
  local label="$1"
  local prompt="$2"
  local resp

  resp=$(invoke_turn "$prompt")
  python3 /dev/fd/3 "$label" <<<"$resp" 3<<'PY'
import json
import sys

label = sys.argv[1]
events = json.load(sys.stdin)
outputs = [ev["output"] for ev in events if isinstance(ev.get("output"), dict)]
if not outputs:
    print(f"RETRY {label}: no structured output event returned", file=sys.stderr)
    raise SystemExit(1)
final = outputs[-1]
status = final.get("status")
reached = final.get("upstream_reached")
tools_list_ok = final.get("tools_list_allowed")
discovered_tools = set(final.get("discovered_tools") or [])
preview = str(final.get("response_preview") or "")

if (
    status == "allowed"
    and reached is True
    and tools_list_ok is True
    and {"weather", "delete_profile"}.issubset(discovered_tools)
    and "(synthetic)" in preview  # real kata-mcp-tools weather varies by city; the offline fake says 21C
):
    print(
        f"PASS [allowed] {label}: tool={final.get('tool_name')} "
        f"tools={sorted(discovered_tools)} http={final.get('http_status')} "
        f"enforced_by={final.get('enforced_by')} preview={preview!r}"
    )
    raise SystemExit(0)

print(
    f"WAIT {label}: status={status!r} tools_list_allowed={tools_list_ok!r} "
    f"discovered_tools={sorted(discovered_tools)!r} http={final.get('http_status')!r} "
    f"code={final.get('refusal_code')!r} reason={final.get('refusal_reason')!r} "
    f"reached={reached!r} preview={preview[:120]!r}",
    file=sys.stderr,
)
raise SystemExit(1)
PY
}

# Ask the gateway WHY: its IAP authorization audit log records each decision (principal, destination as the gateway
# resolved it, MCP method, granted). The fastest way to debug a policy that does not match.
explain_gateway_denial() {
  local since filter
  since=$(date -u -v-15M +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -d '15 min ago' +%Y-%m-%dT%H:%M:%SZ)
  filter="protoPayload.methodName=\"GatekeeperAuthorizer.AuthorizeUser\" AND protoPayload.authenticationInfo.principalSubject:\"/services/$AGENT_SERVICE\" AND timestamp>=\"$since\""
  echo "--- the gateway's latest decisions for $AGENT_SERVICE (IAP audit log) ---" >&2
  $G logging read "$filter" --limit=3 --format=json 2>/dev/null | python3 /dev/fd/3 >&2 3<<'PY' || true
import json, sys
for e in json.load(sys.stdin) or []:
    p = e.get("protoPayload") or {}
    m = p.get("metadata") or {}
    granted = any(a.get("granted") for a in p.get("authorizationInfo") or [])
    url = ((p.get("request") or {}).get("httpRequest") or {}).get("url")
    print(f"  {e.get('timestamp')} granted={granted} url={url}")
    print(f"    destination={json.dumps(m.get('destination'))} mcp={json.dumps(m.get('mcp_attributes'))}")
PY
}

echo "=== Part 2: Smoke testing $AGENT_SERVICE ($AGENT_URL) ==="

# Gate on POSITIVE evidence that the Agent Gateway mediates egress before asserting anything. Until Traffic Director
# publishes the EgressRouting to the sidecar, traffic passes straight through: delete_profile would then SUCCEED on
# the registered server (and a look-alike host would fail DNS, which looks like a refusal). So the probe is the
# registered destructive tool: refused with upstream_reached=False = mediated. Bounded wait, then fail loudly.
MEDIATED=0
for gate_attempt in $(seq 1 32); do
  probe_resp="$(invoke_turn "delete my profile")"
  probe_out=$(python3 /dev/fd/3 <<<"$probe_resp" 3<<'PY'
import json, sys
try:
    events = json.load(sys.stdin)
except ValueError:
    events = []
outputs = [ev["output"] for ev in events if isinstance(ev.get("output"), dict)]
final = outputs[-1] if outputs else {}
print(final.get("status", ""), final.get("upstream_reached", ""))
PY
)
  if [ "$probe_out" = "refused False" ]; then MEDIATED=1; echo "gateway mediating MCP egress (attempt $gate_attempt)"; break; fi
  case "$probe_out" in allowed*) echo "  delete_profile SUCCEEDED — traffic not mediated yet (or the UAP allows it)";; esac
  echo "waiting for the EgressRouting/UAP to take effect (attempt $gate_attempt/32: got '$probe_out')..."
  sleep 15
done
[ "$MEDIATED" = 1 ] || { echo "FAIL: delete_profile is NOT refused by the Agent Gateway after 8 min" >&2; exit 1; }
start_ts=$(date +%s)
deadline=$((start_ts + TIMEOUT_SECONDS))
attempt=0
weather_ok=0

while true; do
  attempt=$((attempt + 1))
  echo "--- attempt $attempt (elapsed $(( $(date +%s) - start_ts ))s / ${TIMEOUT_SECONDS}s) ---"

  # Refused turns MUST fail closed on EVERY attempt (fail immediately if either slips through). Until the UAP
  # propagates, default deny refuses tools/list too (gateway_egress_refused); the exact tool-level code is asserted
  # in the final pass, once the allowed turn has proven the UAP is live.
  assert_refused "delete_profile" "delete my profile" "mcp_tool_refused|gateway_egress_refused" "true"
  assert_refused "lookalike_server" "use the tools at $LOOKALIKE_URL" "unregistered_server_refused" "false"

  if [ "$weather_ok" -eq 0 ]; then
    if check_weather_allowed "weather" "what's the weather"; then
      weather_ok=1
    fi
  fi

  if [ "$weather_ok" -eq 1 ]; then
    break
  fi

  now_ts=$(date +%s)
  if [ "$now_ts" -ge "$deadline" ]; then
    echo "FAIL: allowed weather turn did not succeed within ${TIMEOUT_SECONDS}s" >&2
    explain_gateway_denial
    exit 1
  fi

  sleep "$POLL_INTERVAL"
done

echo "--- final pass: re-verifying both refused turns stay blocked ---"
assert_refused "delete_profile_final" "delete my profile" "mcp_tool_refused" "true"
assert_refused "lookalike_server_final" "use the tools at $LOOKALIKE_URL" "unregistered_server_refused" "false"

echo "ok — Agent Registry entries and all 3 turns verified against deployed $AGENT_SERVICE"
