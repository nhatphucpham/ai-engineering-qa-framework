# RA1 storage foundation (S1)

30/11/2026; baseline `6ba8f15`. This package implements only the isolated storage prerequisite of [RA1](../docs/P4D-RA1-PROTOCOL.md). It has no application factory, listener, gateway, policy/admission/accounting operations or assessment/publication/read overrides. Do not give a legacy Application this store or claim that any full RA1 I/A acceptance group has passed.

`RA1Store(schema, absolute_root, create=True)` is a trusted bootstrap primitive. Its parent directory must already exist. It atomically reserves a new root before identity SQL, directly uses the frozen identity primitives, then creates the frozen runtime tables plus its own exact metadata row. The first runtime marker is `ra1-store-1.0.0`; witness/transition wire versions remain frozen M50. No legacy Store constructor, marker flip, nested write unit or global patch is used.

The profile is `ra1-storage-foundation-1.0.0`, scope `storage_only`. It is not an upgradeable complete RA1 namespace. Future complete RA1 implementation must create fresh namespaces with its own reviewed full schema/profile and must reject these foundation namespaces. S1 exposes inherited storage primitives for testing, not an authorized application API. Direct operator/DB/root/code compromise is outside this trusted reference boundary.

Bootstrap ready is published last, after metadata, witness and owner-bound blobs validate. Failure leaves a failed/partial root and any committed identity/runtime schema retained; constructors reject its adoption or retry. Repair is disabled, including the inherited aborted-transition helper. A trusted exception hook covers five bootstrap boundaries; this is not a power-loss or kill-at-every-instruction proof.

Every store unit delegates to the frozen one-mutex/one-witness algorithm. Its overridden witness check validates the exact schema, storage marker, instance, metadata, eight pinned base files, ready marker and blob-directory ownership at entry and exit. Body metadata changes roll back before a new witness; missing/mismatched authority stays unresolved. Intended bounded errors retain their codes; injected driver unavailability is E_DEPENDENCY and caller programming errors stay distinguishable. No automatic recovery occurs.

Run only with the existing pinned local toolchain and stopped, recognized synthetic cluster:

```text
py -3 -B -m spikes.p4d_ra1_s1.run s1-20261130-rN.json
```

Use an unused result name. The runner refuses active/unrecognized clusters, checks local SQL and identity dependencies plus compatibility before start, reserves an exclusive workspace under the existing ignored `.cache/p4d_g1/` parent and records a pre-effect plan. Case-group admission checks have a 180-second deadline, SQL statement timeout is 15 seconds, child reopen timeout is at most 25 seconds/remaining admission time, and cleanup has its separate 260-second outer budget. DB start precedes the first case-group check; this is not a hard DB-start deadline or 180-second process lifetime. Root coordinates shared DB actions sequentially. Cleanup closes handles and attempts stop independently of bookkeeping errors.

See [results](../docs/RA1-S1-RESULTS.md) and [review](../docs/ra1-s1-results/review.json). Synthetic storage tests are not model/QA execution, provider readiness or full RA1 integration evidence. Existing fixtures and historical failures remain unchanged.
