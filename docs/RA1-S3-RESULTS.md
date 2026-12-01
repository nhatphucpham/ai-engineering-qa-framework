# RA1-S3 admission and atomic intent — 01/12/2026

User authorized continuing development with continuous commit/push of completed CLEAN slices. S2 was independently reviewed and delivered as `55a913626e72f7fa1ca47452c901e440749b6f1a`; that verified clean master/remote commit is the S3 baseline. [Code/boundary](../runtime_ra1/ADMISSION-S3.md), [handoff](NEXT-SESSION-POST-RA1-S3.md), [review/latest status](ra1-s3-results/review.json). Only exact-snapshot independent CLEAN plus required checks permits DONE for the admission-only slice.

S3 implements authenticated reasoning_admit, safe metadata reasoning_read and exact historical receipt replay. It atomically commits one run-bound attempt, immutable RC1-compatible offer, independently funded vector reservation, open send intent, server-owned volatile receiver binding and receipt. Read replay compares canonical bytes, uses current read delegation/services, and has no reservation, receiver or witness effect. The global run binding blocks replacement across new assignments, fences, policies and funded accounts.

The separate operator derivation registry authorizes exact source manifest/lineage and every offered job field, with closed authored raw frame reconstruction and current policy/capability checks. Private raw/coverage aliases stay restricted. Scope pins include actual target/config/policy/grant/actor/source/derivation/bundle context. This is neither generic log sanitization nor authorization by a model's self-hash. No context is released; no response, normalization, assessment or publication occurs.

[R1](ra1-s3-results/s3-20261201-r1.json) and [R2](ra1-s3-results/s3-20261201-r2.json) each passed15 admission groups and remain immutable. Review found remaining exact-type/proof comparison and run-replacement gaps despite those passes; neither is final evidence after the fixes. R3 is the current execution snapshot, with the extra funded-reassignment case. Stable findings R001–R005 and their rationale/fixes are retained in review record.

Actual [R3](ra1-s3-results/s3-20261201-r3.json): **16/16 S3 admission groups PASS**, **83.495 seconds**, **103 source pins before=after=current**, recognized PostgreSQL final **STOPPED**. These are S3-local group IDs; they are **not** the protocol's complete A01–A12/I01–I05 cases. Each group includes multiple variants; group counts are not assertion or product pass rates.

| S3-local group | Actual oracle |
|---|---|
| A01 | New isolated profile, exact target2/2 corpus order; assignment explicitly seeded; credential-authenticated frozen collector helper |
| A02 | Missing, unhashable, foreign receiver and caller-selected owner body denied without effects |
| A03 | Collector accepted flag/fence required; bad registered lineage, float proof with stale hash and inconsistent closed-frame source hash denied safely |
| A04 | Cancel/worker/grant/identity project authority denials leave no admission effects |
| A05 | Independent account capacity and policy reservation bound enforced before allocation |
| A06 | Exactly one attempt/receipt, reserved10/20, immutable offer and original owner, zero assessment/report |
| A07 | Exact retry read-only; changed key/body/attempt denied; corrupt digest/bool receipt and lost owner/grant/worker/assessor authority denied |
| A08 | Two independent connections with distinct attempts race: one write/allocation, one conflict |
| A09 | Both exact-retry read plans forced empty before write: one witness/allocation, two exact replies through race-safe ReplayOnly path |
| A10 | Fresh Python process has no original receiver; metadata replay creates no owner/reservation/witness |
| A11 | Actual frozen cancellation method preserves open intent/reservation; historical exact receipt remains metadata-only |
| A12 | Current Viewer can see history after g revoke; foreign user denied; scope removal makes authorityCurrent false |
| A13 | Lease expiry during post-witness IO rolls all admission SQL back; mismatch retained, no repair |
| A14 | Unimplemented release claim denied, no context bytes emitted |
| A15 | Gateway and user credential expiry after witness/profile read deny metadata with no nonce delta |
| A16 | New assignment/fence/effect, accepted collector fixture, policy2 and funded account2 still cannot replace run's first attempt; both accounts and original binding unchanged |

Setup uses frozen project/create/register/configure/grant/intake/run_start methods via a trusted facade, without a legacy Store constructor, serving an Application factory or calling the ordinary worker dispatcher. It really registers target2/2 at base1/1 then configures to2/2. Worker assignment is seeded; collector acceptance uses a real enrolled credential/current-work unit plus the frozen helper. Controlled SQL mutations/fault hooks test adverse states; they are not real outages, provider execution, power loss or a full scheduler/collector pipeline proof.

[Regression evidence](ra1-s3-results/regression-r1.json):99 existing tools/core/candidate unit tests PASS, zero failures/errors/skips, source pins before=after=current. Those tests do not replace the admission cases or future full integration.

Still absent: release claim/authorized byte sink/full-frame invocation receipt, response/accounting, protected assessor/worker acquisition, guarded public assessment/submit/replay, imported read/export and a shipped transport/application. Token reservation is not measured usage or monetary accounting. All **27 complete RA1 I/A cases remain NOT RUN**, full P4-D/P3-B/P4-E/P5/P6 OPEN, **7/12≈58.3%**, human pending. No real provider/host/model/QA/container invocation, install, pilot or publish. S3 will be committed/pushed only after final CLEAN under the user's ongoing authorization.
