# Bàn giao sau RA1-S12 I02 probe slice — 04/12/2026

## Baseline and delivered scope

Start from the latest pushed `master`, which includes S12 delivery commit `618f58d3b436e08dbac04cf3e74c4f8e8eff82ce`. Immediately after that push, local HEAD and `origin/master` matched and the tree was clean; documentation follow-up commits may be present afterward. S11-A commit `bcb3098614a895c0dc41b056768b6aa6732f3f5a` remains the implementation baseline. The S12 probe slice is recorded in [`RA1-S12-I02-PROBE-RESULTS.md`](RA1-S12-I02-PROBE-RESULTS.md); final actual campaign R3 PASS, independent review CLEAN for the exact bounded scope. R1/R2 ERROR evidence is preserved. The source is `spikes/p4d_ra1_s12_i02/`; campaign command:

```powershell
py -3 -B -m spikes.p4d_ra1_s12_i02.run i02-20261204-rN.json
```

All 27 original formal matrix rows, including all three I02 port rows, remain NOT_RUN. R3 has three PARTIAL_GROUP probe rows and 24 other formal rows remaining. Do not edit the frozen acceptance definition to convert the slice to a full group.

## Next authorized work

Continue the remaining I02 variant matrix in a separately versioned, narrow slice. Read `docs/IMPLEMENTATION-PLAN.md`, `docs/CORE-FRAMEWORK.md`, `docs/PRODUCT-DECISIONS.md`, `docs/REVIEW-WORKFLOW.md`, and `.agents/skills/qa-framework-development/SKILL.md` before changing scope. Compare source and existing S11-A/S12 campaign behavior. Keep synthetic fixtures and all prior evidence byte-preserved. Obtain independent review on the actual current source/results, fix findings with stable IDs, rerun only when source behavior changes or the next actual slice requires it, and keep the DB stopped between campaigns.

Continue I02 coverage across candidate/receipt/acceptance/worker/submit authority variants, including each required pinned input or mutation class defined by the original acceptance contract. Do not seed acceptance outcomes or claim full-group completion until every original I02 predicate and required positive/negative case is exercised against all three ports with exact current source pins and required check evidence. If an actual provider, project, key, human decision, product target, or production stack becomes necessary, retain it as an explicit open gate.

## Persistent boundaries

- User has authorized continued work and commit/push after a scoped PASS plus independent CLEAN. Commit/push each review-complete slice; verify remote and local hashes after pushing.
- The user requested hourly continuation after reset. Use the existing heartbeat; do not spend a reset credit.
- Keep data synthetic. Do not contact real providers/accounts/projects/keys, install, pilot, publish, or self-approve human/stack/target gates.
- Product progress remains 7/12; full S5, RA1, P3-B, P4-D, P4-E, P5, P6, and human gates stay open.
