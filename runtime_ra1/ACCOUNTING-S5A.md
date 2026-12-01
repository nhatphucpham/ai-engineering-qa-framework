# RA1-S5-A accounting foundation

Fresh profile `ra1-accounting-foundation-1.0.0`, scope `accounting_only`, extends frozen S4 in a new namespace. Never open or migrate S1–S4 roots with this profile. This is a synthetic accounting prerequisite; S5-B response observations, three independent response mappers and candidate normalization remain unimplemented. Full RA1 integration and product gates remain OPEN.

An original volatile release handle must have one actual full-frame S4 fixture admission and its durable receipt. An AFTER INSERT trigger anchors the receipt ID, release ID and payload digest inside the original receipt transaction. A private channel seal requires the receipt ID returned by that successful local delivery and the same anchored payload/frame. Inter-unit substitution or a post-delivery seal failure leaves a spent handle without a seal. No resend or process-reopen reconstruction exists.

`operator_enroll_usage(admin, handle, counts)` independently enrolls an accounting-specific authored event, bound to project/run/attempt/owner/offer/release/invocation. This is a trusted synthetic operator facility, not a public RPC and not provider usage attestation. `register_usage(handle, enrollment_id)` accepts only that prior enrollment through the original live process channel, commits an unconsumed observation and increments the attempt version before returning its ID. Count pairs cannot be supplied to `reasoning_account` on the wire. Missing/partial-frame delivery has no accounting channel in this slice; expansion belongs to later reviewed work.

The strict `reasoning_account` RPC additionally needs the original private `channel` object for a new reduction. It reads only independently enrolled final usage, checks current gateway/project/policy/read scope, and serializes the reduction with the shared store connection gate. It intentionally permits accounting after cancel, attempt/lease expiry or loss of ordinary send authority while the original gateway read scope remains current. No candidate, send, assessment or publication is created.

| Observation | Durable accounting effect |
|---|---|
| `null` unknown | Consume the observation audit, keep reservation and open intent pending; never guess zero. If already reconciled, retain the settled state. |
| Exact two nonnegative integers within the original offer bounds | First settlement replaces held reservation with actual consumed counts and closes intent. A matching later final count adds audit only. |
| Boolean, float, negative or malformed count vector | Commit sticky incident and safe `E_INTEGRITY`; preserve balances and prior intent state. |
| Above either original offer bound | Commit sticky incident and safe `E_BUDGET`; preserve balances. |
| Counts contradict a previous final settlement | Commit sticky incident even with stale CAS; preserve settled consumption. |

Ordinary valid/unknown accounting requires the current attempt version. A stale request leaves its observation pending. Any unconsumed observation fences effective authority; incident on the exact attempt policy account also fences it. An unrelated account for another policy does not affect that fence. The ledger, original offer reservation, actual account and `intentOpen` must agree before any ordinary reduction, diagnostic read or account receipt replay. Corruption fails closed; runtime never repairs it. An account incident can precede ledger reduction; diagnostic authority is already false, and the next accounting observation makes the ledger incident sticky.

Incident/error outcome, observation consumption, attempt version and idempotency receipt share one SQL transaction. The filesystem witness is written before SQL commit and is not transactional with PostgreSQL. The safe incident error is returned after commit. Exact committed replay is read only under current gateway scope, verifies the enrolled source and durable delivery frame again, and returns the historical operation result; it needs no private channel. A fresh service cannot reconstruct the channel for a new mutation. A18 measures a fresh connection/service in the same process, rather than process exit. A22 injects an exception after witness persistence and before SQL commit, demonstrates SQL rollback with a witness mismatch and keeps the namespace uncertain. A genuinely lost commit acknowledgement can have an unknown SQL outcome; never infer rollback or repair/retry that namespace from missing acknowledgement.

Run only on the recognized stopped synthetic cluster with existing pinned dependencies:

```text
py -3 -B -m spikes.p4d_ra1_s5a.run s5a-20261202-rN.json
```

Use a fresh unused evidence name and root each time. The runner preflights toolchain, identity, compatibility, stopped cluster and input pins before effects, writes a budget plan, stops the DB independently in cleanup and preserves failed rounds. [Results](../docs/RA1-S5A-RESULTS.md), [review record](../docs/ra1-s5a-results/review.json) and [handoff](../docs/NEXT-SESSION-POST-RA1-S5A.md) define the reviewed snapshot and remaining work. SQL assignment/collector facts are explicitly seeded; no ordinary worker dispatcher, provider/model call or full I/A case runs here.
