# RA1-S2 management-only reference

01/12/2026, baseline `f73fbe4`. [RA1 design](../docs/P4D-RA1-PROTOCOL.md), [results](../docs/RA1-S2-RESULTS.md), [review](../docs/ra1-s2-results/review.json). This is a new immutable `ra1-control-foundation-1.0.0` profile, scope `management_only`, with no application factory or HTTP listener. Do not promote an S1 namespace, or serve legacy Application against this store. Future full RA1 must create fresh namespaces/profile; this bounded S2 reference is not an in-place migration target.

`ControlStore` reuses the byte-pinned S1 bootstrap and frozen one-mutex/one-witness algorithm. Its internal `_notify(metadata_written)` creates the six control/catalog tables in the same unpublished SQL transaction, before the first witness. Its own metadata/ready profile keeps S1 and S2 mutually incompatible. Interrupted bootstrap may retain S1-shaped creating/failed markers because S1 owns those writes; both constructors reject them as usable roots. No marker flip or repair occurs.

Each unit checks S1 pins/witness/blob owner and S2 pins/table presence, categorical PK/FK/CHECK counts and per-table NOT NULL column counts. This detects missing tables/constraint categories; it is **not** an exact physical DDL fingerprint or protection against an operator replacing constraints with weaker equal-count definitions. Direct DB/root/loaded-code operator compromise remains outside the trusted reference boundary. PostgreSQL18 includes NOT NULL as constraint type `n`; the category guard explicitly selects p/f/c and checks nullability separately. See the [official catalog definition](https://www.postgresql.org/docs/18/catalog-pg-constraint.html), read 01/12/2026.

`Management.dispatch_authority(user_token, raw_utf8_bytes)` accepts the versioned strict RA1 request shape and implements only:

- `gateway_enroll`: current Admin; all projects must exist and be enabled. Generates one g credential, stores only kind-separated digest/epoch/DB expiry. Duplicate enrollment conflicts; there is no reissue/recovery reply.
- `gateway_revoke`: current Admin and expected epoch; disables and increments atomically. Stale/repeated revocation adds no effect.
- `policy_set`: current Owner/Admin, base config+policy and RA head CAS. Requires base outboundProviders empty, authored_fixture/network disabled, approved source subset and exact stored safe-source bytes/revision plus separately operator-enrolled route/model/enrollment/echo/derivation selectors. A well-shaped request cannot enroll its own authority. Immutable versions and current pointer commit in the same unit.

The full request decoder covers the ten-op schema, duplicate/nonfinite/UTF-8/64KiB checks, strict integer wire types and unique port IDs. Seven unimplemented operations are denied with operation:null; no dynamic dispatch exists. A recognized supported operation stays in a safe error envelope even if its parameters fail. Fixed errors contain no input echo, credential, path, SQL or diagnostic. A failure after witness publication can leave uncertainty despite SQL rollback; later opening/work stays denied and no automatic repair occurs.

`gateway_unit(g_credential, project)` is an internal composition primitive, not a wire operation or a user-supplied callback. It opens a token=None Store unit, authenticates g digest/current epoch/project/DB time inside it, and appends credential expiry to final deadlines. It checks authoritative identity project enabled, runtime project/config enabled, exact current policy parent/hash/enabled, approved source bytes and capability registry under the same mutex. It is a read primitive here; future attempt/admission writes still need their own reviewed composition.

The g credential enrollment reply is private **in-process** data owned by the trusted fixture caller, with an owned stdin pipe used by the independent reopen probe. This is not a shipped protected transport, secret vault or model-facing result. Never log/export its result. No generic network pipe, secret custody service, public endpoint or actual bounded outbound reasoning release is implemented. Registry enrollment in tests is trusted SQL bootstrap, never a command available to Admin/Owner/model requests.

Run an exclusive actual management campaign with the existing stopped, recognized pinned local cluster:

```text
py -3 -B -m spikes.p4d_ra1_s2.run s2-20261201-rN.json
```

The runner checks tooling, identity and compatibility/import prerequisites before DB start, records a pre-effect plan and creates new roots/schemas under the existing ignored .cache/p4d_g1 parent. It admits case groups with a 240-second elapsed threshold, SQL statements have 15-second timeout, child reopen at most25 seconds/remaining time, and DB cleanup has its separate260-second outer timeout. DB start precedes the first case-group check; this is not a hard240-second process or start deadline. Root coordinates shared DB actions sequentially; finalization independently closes handles, checks source pins and stops the DB. It never executes QA/model/provider work.
