# RA1-S12 I02 audience and revocation probe slice — 04/12/2026

## Delivery status

**DONE for this bounded probe slice — actual campaign PASS and independent review CLEAN.** This does not complete I02 or RA1. The original acceptance definition remains unchanged: all 27 formal matrix rows, including the three I02 port rows, remain `NOT_RUN`; R3 has three `PARTIAL_GROUP` probe rows plus 24 other formal rows remaining.

Delivery commit `618f58d3b436e08dbac04cf3e74c4f8e8eff82ce` was pushed to `origin/master`; local HEAD and remote branch matched after push, and the working tree was clean.

Baseline: `bcb3098614a895c0dc41b056768b6aa6732f3f5a` (S11-A I01 actual delivery). The new versioned implementation is under [`spikes/p4d_ra1_s12_i02/`](../spikes/p4d_ra1_s12_i02/). It uses three separate synthetic ports: `local_host`, `openai`, and `anthropic`.

## Scope exercised

For each port, the campaign exercised 17 unique denied operations: private candidate/receipt audience and wrong-target attempts, private receipt audience checks, plus public submit role denials. The source asserts full observed-state equality after each denied probe. It then performed genuine assessor acceptance, disabled/revoked the gateway (epoch 1→2), and attempted receipt and submission using the previously assigned worker lease. Both post-revoke worker operations returned `E_DENIED`.

Across all three ports, the run remained `analyzing`; the accepted assessment remained present; report/publication/report-ready counts stayed zero. Safe Viewer metadata changed as expected: before revocation the candidate was available, unaccepted, and current; after acceptance and revocation it was unavailable, accepted, no longer current, and still had no report. No candidate packet body was emitted. The slice does not cover the remaining I02 pin/mutation variants.

## Campaign evidence

The final campaign is [`i02-20261204-r3.json`](ra1-i02-results/i02-20261204-r3.json): PASS in 106.591 seconds, all three partial rows PASS, DB final status `STOPPED`, and 207 source pins identical before, after, and against current files. The independent reviewer verified 17 unique denials per port and the 207 pins; final verdict CLEAN for this bounded slice. No database rerun was part of review.

Failed attempts are retained without being rewritten: [`r1`](ra1-i02-results/i02-20261204-r1.json) ERROR (pre-revoke Viewer assertion), [`r2`](ra1-i02-results/i02-20261204-r2.json) ERROR (expected-value assertion contradicted by safe Viewer metadata). Both recorded DB final `STOPPED`; neither is counted as a completed check. The corrections and final evidence are visible in the versioned implementation and R3.

The campaign explicitly labels `acceptanceGroupStatus: NOT_RUN`, each check as `PARTIAL_GROUP`, and `remainingNotRun: 24`; none of the three probe rows changes a formal matrix row to PASS. `docs/ra1-design/acceptance.json` was not modified. Existing regression evidence (99 PASS) and S11-A I01 evidence are retained, not rerun or represented as this slice's tests.

## Limits and next work

Continue the omitted I02 variants from [`NEXT-SESSION-POST-RA1-S12-I02.md`](NEXT-SESSION-POST-RA1-S12-I02.md). Preserve the original acceptance file and failed campaign artifacts. Do not infer full I02, full RA1, product readiness, or human approval from this result. The experiment remains synthetic and local; no real provider, account, project, key, pilot, installation, or publication was used.
