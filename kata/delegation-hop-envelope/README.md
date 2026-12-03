# `delegation-hop-envelope`

**Per-hop conditional delegation envelope**

**Lesson:** Stop the user's token at the front door; mint a fresh, short-lived, request-bound, single-callee envelope at every hop that narrows caveats monotonically, re-judges the region lease on every leg, evaluates only the outermost actor, blocks replays on side effects, and fails closed when the root grant is revoked.

No LLM, no credentials, no network — runs on a laptop; optional cloud tier deploys it to your own Google Cloud project and removes it again.

## The problem

Suppose Alice approves an EU-only order shipment that crosses three services: intake, planner, and fulfillment. With the naive policy in `delegation_hop_envelope/broken/envelope.py`, services can forward Alice's raw bearer token across hops and wave through altered bodies, wrong audiences, expired or oversized lifetimes, replayed shipment calls, widened limits, forged prior-actor chains, revoked grants, and out-of-region fulfillment. Valid service signatures alone never stop a downstream hop from exceeding Alice's mandate.

## How this kata solves it

- **Mint a fresh pass per hop.** `delegation_hop_envelope/fixed/envelope.py` stops the user token at admission and signs a short-lived envelope bound to one callee and request.
- **Narrow caveats and verify outermost actor.** Every hop enforces express delegation, strictly narrowed caveats, and outermost actor trust, treating nested prior actors as informational.
- **Block side-effect replays while allowing reads.** `JtiReplayStore` claims each token id once on mutating destinations while permitting idempotent retries on read-only hops.
- **Re-judge region lease and root revocation.** Each hop checks the region lease and `RevocationRegistry`, logging a soft denial in observe mode or failing closed.

## Solution architecture

How the user's token stops at the front door and each downstream hop mints and verifies its own conditional envelope.

```mermaid
flowchart TB
    caller(["Caller with user token<br/>adk web · smoke.sh"])
    door["Front door issuer<br/>delegation_hop_envelope/phases.py"]
    hop2["Intake to planner hop<br/>delegation_hop_envelope/phases.py"]
    hop3["Planner to fulfill hop<br/>delegation_hop_envelope/phases.py"]
    policy{"Envelope verifier<br/>delegation_hop_envelope/fixed/envelope.py"}
    replay[("Side-effect replay store<br/>JtiReplayStore")]
    revoke[("Root revocation registry<br/>RevocationRegistry")]
    refused["Refused or would-refuse<br/>lease · replay · revoked"]
    synth["Chain ledger synthesizer<br/>delegation_hop_envelope/phases.py"]

    subgraph cloud["Cloud tier (optional)"]
        cloudrun["Private Cloud Run service<br/>setup.sh"]
    end

    caller -->|"1 · user bearer"| door
    door -->|"2 · signed root grant"| hop2
    hop2 -->|"3 · allowed read hop"| hop3
    hop2 -->|"3 · hop refused"| refused
    hop3 -->|"4 · allowed mutating hop"| synth
    hop3 -->|"4 · lease or replay fail"| refused
    refused -->|"5 · floor chain status"| synth
    hop2 -.->|"verify envelope"| policy
    hop3 -.->|"verify envelope"| policy
    policy -.->|"claim mutating jti"| replay
    policy -.->|"check root grant"| revoke
    cloudrun -.->|"hosts ADK API"| door
```

1. The caller presents a user bearer token at the front door, which stops it from traveling downstream.
2. The front door signs a root grant with mandate caveats and passes it to the intake-to-planner hop.
3. Intake mints a short-lived read-only envelope verified by `delegation_hop_envelope/fixed/envelope.py`; valid calls continue to fulfillment, while refusals halt the chain.
4. Planner mints a narrowed mutating envelope that checks `JtiReplayStore`, `RevocationRegistry`, and the region lease; failures route to refusal or soft denial.
5. The synthesizer collects every hop decision and floors the overall chain status to the weakest hop outcome.

## What goes wrong (`broken/`)

[`delegation_hop_envelope/broken/envelope.py`](delegation_hop_envelope/broken/envelope.py) passes authority down the chain without hop-level boundaries:

- **Forwarded user bearer token:** sends `user-bearer:...` across hops instead of stopping it at the front door.
- **No single-callee audience check:** ignores `aud`, so a pass minted for one service works on another.
- **Unbound request:** ignores `rq = {htm, htu, bh}`, so a tampered method, URI, or body passes verification.
- **Unbounded or ignored TTL:** accepts lifetimes past the 300 s hard cap and expired tokens past `exp`.
- **No side-effect replay guard:** allows replaying a single-use `jti` on mutating destinations.
- **Ignored region lease:** lets an out-of-region callee (`us-east` when the grant allows only EU regions) execute even in `enforce` mode, and logs no `would_refuse` in `observe` mode.
- **Unchecked redelegation and widening caveats:** allows redelegation without `can_delegate=True` or `remaining_hops > 0`, and allows child hops to widen scopes or limits.
- **Trusted nested prior actors:** grants access based on an unverified nested `prior_actors` list instead of the outermost `act["sub"]`.
- **No cascading revocation:** ignores revocations of `root_grant.grant_id` on downstream hops.

## The primitive (`fixed/`)

```
user bearer ──▶ [front_door] ──(user token stops; signed RootGrant minted)──▶ intake (eu-west)
                                                                                  │
                 ES256 envelope: aud=planner, rq={htm,htu,bh}, 60s TTL,           │
                 narrowed caveats, read-only (retries ok)                         ▼
                                                                           planner (eu-central)
                                                                                  │
                 ES256 envelope: aud=fulfill, rq={htm,htu,bh}, 60s TTL,           │
                 single-use jti (side_effects=True), region lease check           ▼
                                                                      fulfill (eu-central | us-east)
                                                                                  │
                                                                                  ▼
                                                                          synthesize_chain
                                                                (completed | would_refuse | refused)
```

[`delegation_hop_envelope/fixed/envelope.py`](delegation_hop_envelope/fixed/envelope.py) mints and verifies an ES256 (P-256) envelope at every hop:

- **Front-door stop:** exchanges the user bearer token for a signed `RootGrant` and refuses any forwarded `user-bearer:` token downstream.
- **One callee, one request:** signs `aud` for a single callee and binds `rq = {htm, htu, bh}` to the exact HTTP method, URI, and canonical body digest.
- **Short TTL:** defaults to 60 s, refuses any lifetime over 300 s at both mint and verify, and fails closed past `exp` against an injectable UTC clock.
- **Side-effect replay protection:** claims `jti` in `JtiReplayStore` on destinations with `side_effects=True` while allowing idempotent retries on read-only hops.
- **Monotonic delegation and outermost actor:** requires `can_delegate=True` and `remaining_hops > 0`, narrows caveats against both parent and root grant, and checks only the outermost `act["sub"]` against `receiver.trusted_callers` (recording `prior_actors` as telemetry only).
- **Per-hop region lease and cascading recall:** checks `receiver.region in cond.allowed_regions` on every hop (`would_refuse` in `observe`, `refused` in `enforce`) and checks `RevocationRegistry` for `root_grant.grant_id` so one revocation invalidates the whole chain.

Key files:

| File | Purpose |
|---|---|
| [`delegation_hop_envelope/broken/envelope.py`](delegation_hop_envelope/broken/envelope.py) | Broken starting point that forwards user tokens and skips hop checks |
| [`delegation_hop_envelope/fixed/envelope.py`](delegation_hop_envelope/fixed/envelope.py) | Reference ES256 per-hop mint and verify implementation |
| [`delegation_hop_envelope/models.py`](delegation_hop_envelope/models.py) | `Caveats`, `RootGrant`, `ServiceIdentity`, `HopRequest`, `HopDecision`, `KeyRing`, `JtiReplayStore`, `RevocationRegistry` |
| [`delegation_hop_envelope/phases.py`](delegation_hop_envelope/phases.py) | Deterministic `@node` workflow phases (`front_door` → `intake` → `planner` → `fulfill` → `synthesize_chain`) |
| [`delegation_hop_envelope/flows.py`](delegation_hop_envelope/flows.py) | Both ADK 2.x workflow expressions (`dynamic` and `graph`) |
| [`delegation_hop_envelope/tests/test_delegation_hop_envelope.py`](delegation_hop_envelope/tests/test_delegation_hop_envelope.py) | Offline `InMemoryRunner` tests (both expressions), discovery check, and REST contract test |

## The guarantee

- **Invariant:** For every hop minted and verified by `delegation_hop_envelope/fixed/envelope.py`, user bearer tokens (`USER_BEARER_PREFIX`) never travel past the front door; every hop carries an ES256-signed envelope bound to one `aud` and one canonical request (`rq = {htm, htu, bh}` verified in constant time) with TTL in `(0, 300]` s bounded by `root_grant.expires_at`; caveats narrow monotonically and require express `can_delegate` with strictly decreasing `remaining_hops`; only the outermost `act` is authorized (nested prior actors are informational only); mutating destinations (`side_effects=True`) claim `jti` once in `JtiReplayStore` while read-only hops allow retries; every hop re-evaluates the region lease (`would_refuse` in `observe`, `refused` in `enforce`); and revoking `root_grant.grant_id` fails closed across the entire chain.
- **Assumes:** The front door authenticates the end user and signs `RootGrant` honestly; each workload's ES256 private key in `KeyRing` is uncompromised; `JtiReplayStore` and `RevocationRegistry` are shared and consistent across verifying hops; `receiver.region` and `receiver.side_effects` metadata are authoritative; and `clock` is monotonic UTC.
- **Does not cover:** Hardware-backed key custody or X.509/SPIFFE transport mTLS (covered by `stock_agent_identity`), distributed replay-store replication lag across regions, preventing a compromised authorized outermost actor from misusing its narrowed grant within the allowed region and budget, a rogue intermediate minter holding a valid key widening its child's caveats back up to the root grant's bounds — the receiver checks each envelope against the root grant, not against its parent envelope (chained attenuation, as in macaroons or Biscuit, is not implemented) — or verifying HTTP headers beyond `{htm, htu, bh}`.
- **Proved by:** `test_1_happy_in_region_chain_completes`, `test_2_forwarded_user_token_refused`, `test_2b_mint_never_forwards_user_bearer_token`, `test_3_audience_mismatch_refused`, `test_4_tampered_request_body_refused`, `test_5_over_cap_ttl_refused`, `test_5b_over_cap_ttl_also_refused_at_verify`, `test_6_expired_ttl_refused`, `test_7_replay_on_mutating_hop_refused_while_readonly_retry_allowed`, `test_8_out_of_region_hop_observe_vs_enforce`, `test_9_unauthorized_redelegation_refused`, `test_10_monotonic_caveat_widening_refused`, `test_11_forged_prior_actor_escalation_refused`, `test_12_cascading_root_grant_revocation_refuses_chain`, `test_adk_rest_api_matches_smoke_contract`, `test_es256_signature_is_jws_raw_r_s_not_der`.

## Design notes and standards

- **Per-hop single-audience envelopes over forwarding the user bearer token.** Forwarding one user token — lets any compromised hop replay it against other audiences or bodies; minting a fresh ES256 pass bound to `{aud, htm, htu, bh}` confines blast radius.
- **Authorize only the outermost `act` claim over nested prior actors.** Granting access from inner `act.act` entries — lets a caller forge an elevated prior actor; treating nested entries strictly as informational audit data aligns with RFC 8693 §4.1.
- **Side-effect-aware `jti` replay protection over global or omitted checks.** Blocking all retries or skipping replay checks — breaks idempotent read hops or allows duplicate shipments; claiming `jti` only when `side_effects=True` protects mutations without breaking safe retries.
- **Enforce the `300` s TTL cap and root-grant caveat bounds at mint and verify.** Checking limits only at mint — lets a rogue minter with a valid key exceed the `300` s TTL cap or the root grant's bounds; re-verifying caps, root signature, and root-grant caveat bounds at the receiver enforces defense in depth against exceeding the root grant (though not against an intermediate minter re-widening a child back up to root-grant bounds; see **Does not cover** above).
- **Builds on:** JSON Web Signature / JWT ES256 (RFC 7515 / RFC 7518 §3.4 / RFC 7519: `iss`, `sub`, `aud`, `iat`, `exp`, `jti`), OAuth 2.0 Token Exchange actor claims (RFC 8693 §4.1 `act`), DPoP-style method and URI binding (RFC 9449 `htm`, `htu`) plus a request-body digest `bh` of this kata's own (HTTP body binding is standardised separately: HTTP Message Signatures, RFC 9421, with Digest Fields, RFC 9530), SHA-256 canonical JSON digests, and ADK `Workflow` / `@node` events.
- **Related work:** Macaroons, Biscuit, and UCAN define cryptographic chained caveat attenuation (differs: this kata re-signs each hop against a signed root grant rather than chaining parent envelopes; see *Does not cover*); Transaction Tokens (IETF draft `draft-ietf-oauth-transaction-tokens`) and OAuth Identity and Authorization Chaining Across Domains (IETF draft `draft-ietf-oauth-identity-chaining`) cover multi-hop call-graph context and cross-domain delegation; RFC 9396 (OAuth 2.0 Rich Authorization Requests) defines structured authorization constraints; RFC 9421 (HTTP Message Signatures) with RFC 9530 (Digest Fields) standardizes HTTP request and body signing (this kata teaches a minimal `{htm, htu, bh}` claim alongside RFC 9449).
- **Where the standard is silent:** RFC 8693, RFC 9396, RFC 9449, RFC 9421/9530, and the OAuth Transaction Tokens and Identity Chaining drafts do not specify side-effect-scoped `jti` replay rules (single-use on mutations while permitting read-only retries), per-hop region-lease re-judgment with `observe`/`enforce` modes, or cascading root-grant revocation across single-audience hop envelopes (and unlike macaroons, Biscuit, or UCAN, this kata checks hop bounds against the root grant rather than chained parent tokens).

## Run it

From this kata folder (requires Python 3.13 and `uv`):

```bash
uv venv && uv pip install -e .

# Reference implementation (green: 29 passed, 22 skipped)
uv run pytest -q

# Starting point for the exercise (red: 24 failed, 5 passed, 22 skipped)
KATA=broken uv run pytest -q

# Interactive web UI (root app, or pass delegation_hop_envelope/apps for dynamic + graph)
uv run adk web .
```

Tests named `*broken*` are author self-checks proving `broken/` still exhibits its failures; they are skipped unless you set `KATA_SELFCHECK=1` (`KATA_SELFCHECK=1 uv run pytest -q` runs all 50 tests).

Sample inputs to try in `adk web`:
- Plain prompt: `"ship order ORD-204 to us-east observe"` or `"ship order ORD-204 to us-east"`
- JSON fault triggers: `{"fault": "replay_mutating"}` or `{"fault": "revoked_root"}`

## The exercise

1. Run `KATA=broken uv run pytest -q` and confirm 24 tests fail.
2. Implement the per-hop conditional delegation envelope in [`delegation_hop_envelope/broken/envelope.py`](delegation_hop_envelope/broken/envelope.py) without editing any test file:
   - Refuse forwarded `user-bearer:...` tokens and mint a fresh ES256-signed envelope per hop.
   - Bind `aud` to the single callee and `rq = {htm, htu, bh}` to the exact method, URI, and canonical body digest.
   - Enforce the 60 s default TTL, 300 s hard cap at mint and verify, and expiry at `exp`.
   - Claim `jti` in `replay_store` on `side_effects=True` destinations while permitting retries on read-only hops.
   - Require `can_delegate=True`, `remaining_hops > 0`, and monotonic caveat narrowing against parent and root grant.
   - Evaluate only the outermost `act["sub"]` against `receiver.trusted_callers`; record nested `prior_actors` as telemetry only.
   - Check `revocations.is_revoked(root_grant.grant_id)` on every hop.
   - Re-check `receiver.region in cond.allowed_regions` on every hop (`would_refuse` in `observe`, `refused` in `enforce`).
3. Re-run `KATA=broken uv run pytest -q` until all 28 active tests pass (22 skipped, 0 failed).

## Cloud tier (optional)

Deploy the fixed app to Cloud Run in your own Google Cloud project, run the live REST smoke check, and remove everything again:

```bash
PROJECT_ID=<your-project> ./setup.sh && ./smoke.sh; ./teardown.sh
```

`./setup.sh` runs the idempotent shared bootstrap (enables Cloud Run, Artifact Registry, and Cloud Build; creates image repo `kata` and zero-role service account `kata-run`; writes `./env.sh`) and then builds and deploys `kata-delegation-hop-envelope`. Always run `./teardown.sh`, even if `./smoke.sh` fails. When you are finished with every kata, remove the shared repo and service account with `./teardown.sh --shared`.

Built with: ADK 2.x workflows (dynamic + graph), InMemoryRunner.

## Where you saw this

When a person approves a task that spans a chain of agents across regions, valid workload identities alone are not enough if a downstream hop steps outside the grant's region lease. This kata stops the user's token at the front door and mints a short-lived, single-callee envelope bound to each exact request. Every hop re-checks the region lease (`would_refuse` in observe, `refused` in enforce), narrows caveats monotonically without trusting prior-actor lists, blocks side-effect replays, and fails closed on root revocation.

## Which question it answers

Of the four platform questions (in claim order — *What may it do, and spend, right now?* · *Whose agent is it?* · *Can you prove it?* · *Can it be taken back?*):

1. **What may it do, and spend, right now? (Scrutinise)** — *Paired.* Every hop re-checks the user's region lease (`observe` vs `enforce`), monotonic caveat narrowing, request binding (`htm`, `htu`, `bh`), TTL cap, and side-effect `jti` replay protection.
2. **Whose agent is it? (Tell apart)** — *Primary.* Each hop mints a single-audience ES256 pass under its own workload identity evaluated solely on the outermost `act`, never forwarding user bearer tokens or trusting prior-actor lists.
3. **Can you prove it? (Witness)** — *Supporting.* Structured per-hop `HopDecision` events record audience, outermost actor, informational prior actors, effective caveats, and refusal reasons across the chain.
4. **Can it be taken back? (Recall)** — *Paired.* Revoking the signed `root_grant.grant_id` once in `RevocationRegistry` cascades immediately, failing closed on every downstream hop without touching individual services.

**The claim behind it:** *The agent acts under authority, not as authority.*
