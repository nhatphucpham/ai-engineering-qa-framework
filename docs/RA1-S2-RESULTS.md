# RA1-S2 gateway and policy control — 01/12/2026

User reported the weekly reset; the account showed0% used and work continued from the recorded S1 next step. Actual clean `master`/remote baseline was `f73fbe4deeae0146b2fc26712dd5e8b284dff6c2`, the verified S1 push. This session implements a new management-only profile: [usage/boundary](../runtime_ra1/CONTROL-S2.md), [handoff](NEXT-SESSION-POST-RA1-S2.md), [review/latest status](ra1-s2-results/review.json). DONE is limited to S2 after exact-snapshot independent CLEAN and checks PASS.

The implementation adds three private operations—gateway enrollment, epoch revocation, further-restricting policy CAS—and a current g-authentication unit. It reuses immutable S1/frozen storage primitives in fresh namespaces; S1/S2 ready profiles cannot open each other's namespace. The private operator catalog independently pins source bytes/revision/classification and route/model/enrollment/echo/derivation selectors. User credentials, gateway audience and current project/policy authority are checked under the existing transaction mutex, with DB-time expiry through unit completion.

Actual [R1](ra1-s2-results/s2-20261201-r1.json) ended ERROR before a completed group: the constraint guard omitted PostgreSQL18 NOT NULL catalog rows. Actual [R2](ra1-s2-results/s2-20261201-r2.json) ended ERROR after five completed groups: known operation schema errors had operation:null. Both records/source pins/diagnostics remain immutable. RA1S2-R002 and R004 identify those causes; R001 fixes identity-only project disable fencing and R003 adds safe storage/driver error envelopes with rollback/uncertainty controls.

Actual [R3](ra1-s2-results/s2-20261201-r3.json) ran **17/17 management groups PASS** in **34.180 seconds**,70 source pins before=after=current. Every R1/R2/R3 campaign ended with the recognized local PostgreSQL **STOPPED**. Failed/uncertain namespaces remain retained; none of the old S1/G1/M50 namespaces were migrated, reused or repaired. Counts are group counts with multiple variants, not individual assertions or complete product acceptance cases.

| Group | Actual oracle |
|---|---|
| C01 | Fresh management profile, normal S1 still usable, S1/S2 cross opens denied, legacy constructor rejects S2 |
| C02 | 40 strict-wire specimens, safe unknown/unimplemented operation boundary |
| C03 | Actual Owner/Runner/Viewer/foreign user, missing/user-service audience and missing project denial without mutations |
| C04 | Admin g enrollment, digest-only DB custody, duplicate conflict, no new legacy service kind |
| C05 | Owner policy version1, exact base2/2 and all three operator-enrolled port descriptors |
| C06 | Eight source/selector/echo/base/wire/float denial variants; no new policy or nonce |
| C07 | Two independent connections race one policy CAS; one version added, one stale loser, version1 unchanged |
| C08 | Current g succeeds; user/service/fake g/cross-project denied; read has no witness delta |
| C09 | Independent Python process uses owned stdin for private credential and returns bounded safe metadata |
| C10 | Wrong/stale epoch denies; actual revoke increments epoch, old credential fails, no reissue |
| C11 | Credential DB expiry at entry and final unit check denies; no read-witness delta |
| C12 | Restricted source, runtime disable, stale policy parent and identity-only project disable deny current g |
| C13 | Real owner transfer and account disable revoke user authority for management |
| C14 | Two trusted exception boundaries retain unusable partial S2 roots; both profiles reject them |
| C15 | Dropping a required check inside a unit rolls back before witness and store remains usable |
| C16 | User expiry during post-witness IO rolls back gateway SQL; namespace stays unresolved without repair |
| C17 | Injected storage/driver faults after witness return only safe fixed errors; gateway SQL rolled back and reopen unresolved |

Some C12 mutations and C14/C16/C17 faults are explicitly controlled trusted fixture stimuli, not public mutation operations or actual power-loss/server-outage tests. C05 metadata checks for three ports do not repeat or replace RC1 mapper/encoder conformance or show provider execution. Existing regression outcomes and source pins are in [regression evidence](ra1-s2-results/regression-r1.json).

Limitations: in-process private replies are not a shipped protected transport. No attempt/reservation/original receiver, actual full-frame sink, response/accounting, assessor/worker acquisition, guarded assessment/publication/replay or opt-in imported read/export is implemented here. No model/API/host/container/QA invocation, real account/key/project, installation, pilot, publish or new Git mutation. All **15 I +12 A full RA1 cases remain NOT RUN**; this prerequisite evidence does not close A01/A02/A03 or full P4-D. Product stays **7/12≈58.3%**, P3-B/P4-D/P4-E/P5/P6 OPEN, human pending.
