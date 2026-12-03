# `delegation-hop-envelope`

**Per-hop conditional delegation envelope**

**Lesson:** Stop the user's token at the front door; mint a fresh, short-lived, request-bound, single-callee envelope at every hop that narrows caveats monotonically, re-judges the region lease on every leg, evaluates only the outermost actor, blocks replays on side effects, and fails closed when the root grant is revoked.

No LLM, no credentials, no network — runs on a laptop; optional cloud tier deploys it to your own Google Cloud project and removes it again.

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

## Run it

From this kata folder (requires Python 3.13 and `uv`):

```bash
uv venv && uv pip install -e .

# Reference implementation (green: 28 passed, 22 skipped)
uv run pytest -q

# Starting point for the exercise (red: 24 failed, 4 passed, 22 skipped)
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
