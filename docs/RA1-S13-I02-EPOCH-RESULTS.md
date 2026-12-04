# RA1-S13 I02 assessor-epoch revocation probe — 04/12/2026

## Delivery status

**DONE for this bounded slice — actual campaign PASS; source, post-effect, and package reviews CLEAN.** Findings `S13-PKG-R001` and `S13-PKG-R002` are CLOSED. This does not complete I02 or RA1. All 27 rows in the original acceptance matrix remain `NOT_RUN`.

Baseline: pushed commit `35721b391389bad09dc9b04b5af17e77499d5ff8`, which includes the prior S12 probe and handoff. The new versioned runner/source is [`spikes/p4d_ra1_s13_i02/`](../spikes/p4d_ra1_s13_i02/). It starts from a fresh isolated namespace per port and performs actual ordinary acceptance before revoking the intended assessor service.

Delivery commit `3a82a487195e6c0c8c9ad90d00891b47118ebc98` is pushed to `origin/master`; local and remote hashes matched and the working tree was clean after push.

## Probe and observed result

The assigned worker uses its original authenticated credential and lease, and the actual `assessmentDigest` returned by the assessor acceptance. After Admin `service_revoke` disables the assessor and advances its epoch, the worker attempts the private `reasoning_worker_receipt` followed by ordinary `worker_submit`. Both operations return `E_DENIED` for `local_host`, `openai`, and `anthropic`.

After each revoke, the Viewer’s bounded safe metadata reports `authorityCurrent=false`, preserves `assessmentAccepted=true`, and reports no candidate or report. Each run remains `analyzing`; report and publication counts remain zero and no `report_ready` event appears. No private packet body is returned. This verifies the actual service-revocation transition, which disables the service while advancing the epoch; the probe does not isolate those two simultaneous changes from each other.

## Evidence and limits

[`i02-epoch-20261204-r1.json`](ra1-i02-results/i02-epoch-20261204-r1.json) records PASS for all three partial rows in 107.301 seconds, final DB `STOPPED`, and 212 source pins unchanged before, after, and against current files. [`i02-epoch-review.json`](ra1-i02-results/i02-epoch-review.json) records the pre-effect, post-effect and package reviews, including both fixed and closed findings. The result explicitly leaves `acceptanceGroupStatus: NOT_RUN`, with 24 other formal rows remaining. S12’s gateway-revocation probe and its R1/R2 failed histories remain preserved in the same evidence folder.

This slice does not cover the remaining I02 owner/role/grant/config/base-policy/RA-policy/source/capability/lease/target variants, nor other acceptance groups. Do not infer full I02, full RA1, or product/human readiness. The experiment is synthetic; no real provider, project, account, key, installation, pilot, or publication was used.

## Next work

Continue from [`NEXT-SESSION-POST-RA1-S13-I02.md`](NEXT-SESSION-POST-RA1-S13-I02.md). Preserve the frozen acceptance matrix and prior campaign artifacts. Add no PASS to the formal matrix until every required I02 variant is exercised on each port with exact source pins and the required actual oracle.
