# RA1-S1 storage foundation — 30/11/2026

User requested development within the remaining 9% weekly allowance. Clean master baseline was `6ba8f15c5e6b89c2b449effec8c20c66ea337800`, already pushed. This session selects the fresh-store prerequisite from the independently approved [RA1 design](P4D-RA1-PROTOCOL.md). [Code and usage](../runtime_ra1/README.md), [review/status](ra1-s1-results/review.json), [handoff](NEXT-SESSION-POST-RA1-S1.md). Only latest independent CLEAN plus passing exact-snapshot checks permits DONE for S1.

The new storage class reserves an exclusive root before DB effects, creates its RA1 marker directly, binds metadata/instance/source pins/owner blobs/witness, and checks the same profile within the frozen transaction mutex at entry and exit. It rejects legacy/foreign/partial namespaces and disables repair. The scope is storage_only; no application server or listener can be obtained from this package. Future full RA1 needs fresh namespaces and its own complete reviewed profile, not in-place extension of these foundation namespaces.

Actual [R1](ra1-s1-results/s1-20261130-r1.json) ended ERROR after four successful storage groups: a guard incorrectly remapped bounded E_VERSION/E_UNRESOLVED as E_INTEGRITY. It remains immutable, with its original source pins/diagnostic. The reviewer identified the same root cause as RA1S1-R001; R2 follows the correction, including malformed-marker and caller/driver-error regressions. RA1S1-R002 adds identity/compatibility/import preflight before DB start and makes the work-admission deadline distinct from SQL/cleanup timeouts.

Actual [R2](ra1-s1-results/s1-20261130-r2.json) ran **12/12 storage groups PASS**, 18.182 seconds, source pins before=after. These groups include multiple negative variants; 12 is not a count of all individual assertions. Both R1 and R2 ended with the recognized local PostgreSQL **STOPPED**. No old namespace was reused or repaired; new failed/uncertain namespaces remain retained.

| Storage group | Actual R2 oracle |
|---|---|
| S01 | Fresh marker, exact metadata/profile, frozen witness version |
| S02 | One mutation/audit/transition; read leaves authority head unchanged |
| S03 | Independent Python process reopens the same committed instance/head |
| S04 | Legacy/new constructors reject mismatched namespaces; legacy head unchanged |
| S05 | Marker/meta/instance mutation inside unit rolls back before witness/audit |
| S06 | Already-open handle and reopen reject external metadata tampering before body |
| S07 | Partial/malformed markers, cloned directory and swapped root deny |
| S08 | Existing root/schema collision preserves old state, quarantines new partial root |
| S09 | Five trusted bootstrap exception boundaries retain failed roots; reopen denies |
| S10 | Expired deadline rolls back audit with no new authority witness |
| S11 | Wrong search path and repair deny; caller SQL error preserved; injected driver error classified |
| S12 | Deliberate SQL/witness mismatch stays unresolved, retained without repair |

[Regression evidence](ra1-s1-results/regression-r1.json) gives the actual existing core/tools and candidate unit-suite counts, failures/errors/skips and exact source pins. Those tests do not replace RA1 storage cases or future application integration.

Limitations: no gateway credentials/policy tables, attempt/reservation/sink/accounting path, guarded assessment/submit, imported read/export or transport is implemented here. No simultaneous-client/actual crash/power-loss durability proof. Thus all **15 I +12 A complete RA1 cases remain NOT RUN**, even where storage tests provide prerequisite evidence. Full P4-D and P3-B/P4-E/P5/P6 stay OPEN, **7/12 ≈58.3%**, human pending. No provider/native/container/QA invocation, installation, pilot, publish or Git mutation this session.
