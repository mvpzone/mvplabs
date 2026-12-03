# Katas

Small, single-lesson exercises: one bug, one fix, one test, 10–20 minutes. Each folder has the broken and the fixed
code side by side, and a walkthrough on [devnull.fyi/labs](https://devnull.fyi/labs/).

| Kata | Lesson | Walkthrough |
|---|---|---|
| [strict-mocks](strict-mocks/) | A mock that answers anything proves only that your code asked | [15 min](https://devnull.fyi/labs/your-mock-answers-methods-the-sdk-doesnt-have/) |
| [hermetic-suite](hermetic-suite/) | Block outbound DNS and sockets, attribute violations to the owning test, and catch env leaks | [20 min](https://devnull.fyi/labs/make-the-suite-hermetic/) |
| [decision-router](decision-router/) | A model that must choose will always choose: act only above a confidence threshold, otherwise fall back | [15 min](https://devnull.fyi/labs/a-router-that-always-answers-will-misroute/) |

## ADK katas — four questions for every agent

Every agent runtime has to answer four questions: what may it do right now, whose agent is it, can you prove it, and can it be taken back. Each kata below is one self-contained ADK 2.x app with a `broken/` starting point and a `fixed/` reference implementation, both workflow expressions (`dynamic` and `graph`), deterministic offline tests with no LLM or credentials, and an optional Google Cloud tier that deploys and tears down cleanly.

| Kata | Question | Lesson |
|---|---|---|
| [lethal-trifecta-trigger](lethal-trifecta-trigger/) | What may it do? | Permitted tools become an exfiltration path in order: track untrusted read, private read, egress, and hold before the egress runs. |
| [delegation-hop-envelope](delegation-hop-envelope/) | Whose agent is it? | The user's token stops at the front door; each hop gets a fresh, request-bound, single-callee pass that only narrows. |
| [witness-receipt-and-completeness](witness-receipt-and-completeness/) | Can you prove it? | Sign every receipt, chain it, and check the count against an independent counter so a missing record fails closed. |
| [decoy-hold-and-lift](decoy-hold-and-lift/) | Can it be taken back? | Freeze a tripped session read-only without wiping its history; only an independent reviewer with fresher evidence may lift it. |
| [credential-escrow-proxy](credential-escrow-proxy/) | What may it hold? (credentials) | The agent never holds the key: a sidecar injects it only for allowed hosts, after a live revocation check. |
