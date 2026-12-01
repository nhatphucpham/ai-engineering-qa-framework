# RA1-S4 fixed offline release — 02/12/2026

The hourly continuation heartbeat resumed after usage allowance returned; current clean/pushed baseline was0131337543521971ef75e52e1c1a9ce04a6dc130. Ongoing user authorization covers development and commit/push after PASS+CLEAN. [Code/boundary](../runtime_ra1/RELEASE-S4.md), [review/latest status](ra1-s4-results/review.json), [handoff](NEXT-SESSION-POST-RA1-S4.md). DONE is limited to this fixed offline release slice after latest independent exact-snapshot CLEAN.

S4 implements one-time reasoning_release_claim and a private nonserializable one-use driver handle, bounded authorized actual copies into a fixed offline sink, EOF/full-frame verification and a positive issuer-origin sink receipt. It preserves original operation-specific metadata receipts. No candidate/response/accounting/assessment/publication operation is implemented.

[R1](ra1-s4-results/s4-20261202-r1.json) ended ERROR after13 groups because the cancellation test facade lacked the frozen cleanup helper. That record/diagnostic/source pins remain immutable; it is not evidence of a completed cancellation case. Review also found a plaintext reference handed to the sink before bounded authorization (R001), missing held authority/account/execution checks (R002), and self-consistent rather than independently checked encoder wiring (R003).

[R2](ra1-s4-results/s4-20261202-r2.json) passed24 groups after those fixes but predates R004: shared psycopg connection operations could nest transactions across requests. The final version gates every S4 store unit per connection, preserving the global identity mutex across independent connections. Prior passes are bounded to their original source revisions.

Actual [R3](ra1-s4-results/s4-20261202-r3.json): **26/26 S4-local groups PASS**, **75.183 seconds**, **111 source pins before=after=current**, recognized PostgreSQL final **STOPPED**. R1/R2 also ended STOPPED. The last injected post-witness rollback deliberately leaves an unresolved namespace retained without repair. These local group counts include multiple variants and are not complete RA1 I/A gate counts.

| S4-local group | Actual oracle |
|---|---|
| 01 | Fresh release profile rejects opening through prior intent profile |
| 02 ×3 ports | Own frozen local/OpenAI/Anthropic encoder vs actual received bytes; distinct dialect/model/route/enrollment, exact hash/count and receipt attempt/release/owner/invocation bindings |
| 03 | Cross-operation key reuse conflicts without new witness |
| 04 | New receiver/service cannot claim orphaned admission; committed claim replay returns metadata only |
| 05 | Discarded first private delivery cannot be reconstructed by retry |
| 06 ×5 | Zero, prefix, changed, extra and full-bytes-but-missing-EOF streams produce no receipt/invocation; same-owner retry fails. Zero/prefix sink object memory excludes the unreleased context canary |
| 07 | Independent connection commits g revocation after first4096 bytes; next copy stops |
| 08 | Actual frozen cancellation method on another connection stops next copy |
| 09 | Two simultaneous calls using one live handle allow one stream/invocation |
| 10 | Loss after offline invocation/before receipt persistence leaves no durable proof and cannot invoke again |
| 11 | Expired credential at first copy accepts zero bytes and spends the handle |
| 12 | Fresh Python process receives historical claim metadata, no handle/owner regeneration |
| 13 | Missing held reservation denies before claim, with no automatic refill/refund |
| 14 | Held budget incident stops next chunk with reservation preserved |
| 15 | Accepted collector fact change stops next chunk |
| 16 | A different currently valid grant cannot authorize the held offer |
| 17 | A different currently valid worker cannot authorize the held offer |
| 18 | A different currently authorized owner/grant cannot authorize the held offer |
| 19 | Distinct handles concurrently using one store connection each get their own committed receipt without nested transactions |
| 20 | Claim paused post-witness/precommit blocks a second request before SQL; forced rollback yields no claim/handle, then second read denies unresolved before body |

The sink initially owns only digest/length and later authorized copied bytes, not a reference to the expected confidential frame. A deliberately selected synthetic source canary outside the first4096 bytes is absent from the entire serialized sink state after zero/prefix failures. Actual happy paths compare to each port's own encoder and request shape, not just hashes emitted by the same serializer.

Setup really registers distinct scoped target/run bundles before their intakes in a new S4 namespace. Additional assignments and accepted collector facts are explicitly seeded; fixture hooks/SQL changes are controlled negative stimuli, not public operations or real outages. The fixed fixture invocation means one offline sink admission after verified EOF; it is not model/provider/host execution. No ordinary worker end-to-end pipeline or shipped private transport is proven. [Regression evidence](ra1-s4-results/regression-r1.json) records the actual existing core/tools/candidate unit results separately.

Still open: response/accounting observations, protected assessor/worker acquisition, same-transaction assessment/submit/replay, imported read/export, full application/transport and all **27 complete RA1 I/A cases NOT RUN**. No usage reconciliation/refund or monetary accounting is inferred. P3-B/P4-D/P4-E/P5/P6 stay OPEN, **7/12≈58.3%**, human pending. No real API/account/key/project, provider/model/QA/container call, installation, pilot or publish. Commit/push follows exact CLEAN delivery review under ongoing authorization.
