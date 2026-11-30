"""Real SQL/filesystem foundation cases, using no application/model operations."""
import json
import shutil
import subprocess
import sys
import time
import uuid

from runtime_candidate.common import VERSION, Error, canonical, require, strict_json
from runtime_candidate.storage import Store
from runtime_ra1.storage import RA1Store, PROFILE, STORE_VERSION


class Cases:
    def __init__(self, workspace, checks, deadline):
        self.workspace, self.checks, self.handles = workspace, checks, []
        self.deadline = deadline

    def budget(self):
        require(time.monotonic() < self.deadline, 'E_BUDGET')

    def close(self):
        errors = []
        for handle in reversed(self.handles):
            try:
                handle.close()
            except Exception as exc:
                errors.append(type(exc).__name__)
        require(not errors, 'E_UNRESOLVED')

    def create(self, cls=RA1Store, observer=None):
        self.budget()
        schema = 'id_' + uuid.uuid4().hex
        root = self.workspace / schema
        handle = cls(schema, root, create=True, observer=observer)
        self.handles.append(handle)
        return handle

    def denied(self, action, codes):
        self.budget()
        try:
            result = action()
        except Error as exc:
            require(exc.code in codes, 'E_INTEGRITY')
            return exc.code
        else:
            if hasattr(result, 'close'):
                result.close()
            raise AssertionError('Expected bounded denial')

    def head(self, s):
        self.budget()
        return (s.conn.execute('SELECT nonce FROM rt_control').fetchone()['nonce'],
                (s.root / 'authority.json').read_bytes(),
                s.conn.execute('SELECT count(*) AS n FROM audit').fetchone()['n'])

    def mark(self, name, **detail):
        self.budget()
        self.checks[name] = {'status': 'PASS', **detail}

    def run(self):
        s = self.create()
        row = s.conn.execute('SELECT * FROM rt_control').fetchone()
        require(row['version'] == STORE_VERSION and row['instance'] == s.instance)
        require(strict_json((s.root / 'authority.json').read_bytes())['version'] == VERSION)
        require(s.conn.execute('SELECT payload FROM ra1_meta').fetchone()['payload'] == s._metadata())
        require(s._bootstrap() == s._ready_marker())
        self.mark('S01_fresh_profile', schema=s.schema, profile=PROFILE, storageMarker=STORE_VERSION,
                  witnessVersion=VERSION, noLegacyConstructor=True)

        before = self.head(s)
        with s.unit(write=True):
            s.identity.audit(None, 'ra1_s1_storage_test')
        after = self.head(s)
        journal = strict_json((s.root / 'authority-transition.json').read_bytes())
        require(before[0] != after[0] and before[1] != after[1] and after[2] == before[2] + 1)
        require(journal['domain'] == 'm50-authority-transition-1.0.0'
                and journal['version'] == VERSION and journal['nextNonce'] == after[0])
        with s.unit():
            pass
        require(self.head(s) == after)
        self.mark('S02_frozen_unit_witness', auditDelta=1, oneNewTransition=True, readDelta=0)

        child = subprocess.run([sys.executable, '-B', '-m', 'spikes.p4d_ra1_s1.reopen', s.schema, str(s.root)],
                               capture_output=True, text=True, timeout=min(25, max(0.1, self.deadline - time.monotonic())))
        require(child.returncode == 0, 'E_DEPENDENCY')
        reopened = json.loads(child.stdout)
        require(reopened == {'nonce': after[0], 'instance': s.instance, 'profile': PROFILE})
        require(self.head(s) == after)
        self.mark('S03_fresh_process_reopen', sameCommittedHead=True, mutationDelta=0)

        require(self.denied(lambda: Store(s.schema, s.root), {'E_VERSION'}) == 'E_VERSION')
        legacy = self.create(Store)
        legacy_before = self.head(legacy)
        self.denied(lambda: RA1Store(legacy.schema, legacy.root), {'E_UNRESOLVED'})
        self.denied(lambda: RA1Store(legacy.schema, s.root), {'E_UNRESOLVED'})
        require(self.head(legacy) == legacy_before)
        self.mark('S04_legacy_isolation', bothDirectionsDenied=True, legacyUnchanged=True)

        for statement, params, codes in [
            ("UPDATE rt_control SET version='m50-application-1.1.0'", (), {'E_VERSION'}),
            ("UPDATE ra1_meta SET payload='{}'::jsonb", (), {'E_INTEGRITY'}),
            ('UPDATE rt_control SET instance=%s', ('f' * 32,), {'E_INTEGRITY'}),
        ]:
            original = self.head(s)
            def mutate():
                with s.unit(write=True):
                    s.conn.execute(statement, params)
                    s.identity.audit(None, 'should_rollback')
            self.denied(mutate, codes)
            require(self.head(s) == original)
            with s.unit():
                pass
        self.mark('S05_transaction_body_guard', variants=3, witnessAndAuditDelta=0)

        original = self.head(s)
        payload = s.conn.execute('SELECT payload FROM ra1_meta').fetchone()['payload']
        s.conn.execute("UPDATE ra1_meta SET payload='{}'::jsonb")  # Trusted negative fixture only.
        entered = []
        def enter():
            with s.unit(write=True):
                entered.append(True)
        self.denied(enter, {'E_INTEGRITY'})
        self.denied(lambda: RA1Store(s.schema, s.root), {'E_INTEGRITY'})
        require(not entered and self.head(s) == original)
        from runtime_candidate.storage import Jsonb
        s.conn.execute('UPDATE ra1_meta SET payload=%s', (Jsonb(payload),))
        with s.unit():
            pass
        self.mark('S06_existing_handle_and_reopen_guard', badMetaDeniesBeforeBody=True, witnessDelta=0)

        marker = (s.root / 'ra1-bootstrap.json').read_bytes()
        (s.root / 'ra1-bootstrap.json').write_bytes(canonical({'phase': 'creating'}))
        self.denied(enter, {'E_UNRESOLVED'})
        self.denied(lambda: RA1Store(s.schema, s.root), {'E_UNRESOLVED'})
        (s.root / 'ra1-bootstrap.json').write_bytes(marker)
        for value in ([], 'not-a-marker', None, {'phase': 'ready'}):
            (s.root / 'ra1-bootstrap.json').write_bytes(canonical(value))
            self.denied(enter, {'E_UNRESOLVED'})
            self.denied(lambda: RA1Store(s.schema, s.root), {'E_UNRESOLVED'})
        (s.root / 'ra1-bootstrap.json').write_bytes(marker)
        clone = self.workspace / ('clone_' + uuid.uuid4().hex)
        shutil.copytree(s.root, clone)
        self.denied(lambda: RA1Store(s.schema, clone), {'E_INTEGRITY'})
        other = self.create()
        self.denied(lambda: RA1Store(s.schema, other.root), {'E_UNRESOLVED', 'E_INTEGRITY'})
        self.mark('S07_root_and_blob_binding', copiedRootDenied=True, swappedRootDenied=True,
                  partialRootDenied=True)

        original = self.head(s)
        try:
            RA1Store(s.schema, s.root, create=True)
        except FileExistsError:
            pass
        else:
            raise AssertionError('Root collision must reject')
        require(self.head(s) == original)
        collision = self.workspace / ('collision_' + uuid.uuid4().hex)
        try:
            RA1Store(s.schema, collision, create=True)
        except Exception:
            require(strict_json((collision / 'ra1-bootstrap.json').read_bytes())['phase'] == 'failed')
        else:
            raise AssertionError('Schema collision must reject')
        self.denied(lambda: RA1Store(s.schema, collision), {'E_UNRESOLVED'})
        require(self.head(s) == original)
        self.mark('S08_root_schema_collision', oldHeadUnchanged=True, newRootQuarantined=True)

        for stage in ('root_claimed', 'identity_created', 'metadata_written', 'authority_witness_written', 'blobs_created'):
            self.budget()
            schema = 'id_' + uuid.uuid4().hex
            root = self.workspace / schema
            def fault(actual, expected=stage):
                if actual == expected:
                    raise RuntimeError('S1_INJECTED_BOOTSTRAP_FAILURE')
            try:
                RA1Store(schema, root, create=True, observer=fault)
            except RuntimeError as exc:
                require(str(exc) == 'S1_INJECTED_BOOTSTRAP_FAILURE')
            else:
                raise AssertionError('Fault stage not reached')
            require(strict_json((root / 'ra1-bootstrap.json').read_bytes())['phase'] == 'failed')
            self.denied(lambda: RA1Store(schema, root), {'E_UNRESOLVED'})
        self.mark('S09_partial_bootstrap', variants=5, reopenDenied=True, noRepairOrRetry=True)

        original = self.head(s)
        def expired():
            with s.unit(write=True) as (_, deadlines):
                deadlines.append(s.conn.execute("SELECT clock_timestamp()-interval '1 second' AS at").fetchone()['at'])
                s.identity.audit(None, 'expired_rollback')
        self.denied(expired, {'E_STALE'})
        require(self.head(s) == original)
        self.mark('S10_deadline_rollback', newWitnessDelta=0, auditDelta=0)

        original = self.head(s)
        s.conn.execute('SET search_path TO public')
        self.denied(enter, {'E_INTEGRITY'})
        from psycopg import sql
        s.conn.execute(sql.SQL('SET search_path TO {},public').format(sql.Identifier(s.schema)))
        require(self.head(s) == original)
        self.denied(lambda: s.reconcile_aborted_transition(original[0]), {'E_UNRESOLVED'})
        import psycopg
        try:
            with s.unit(write=True):
                s.conn.execute('SELECT * FROM ra1_s1_deliberately_absent')
        except psycopg.errors.UndefinedTable:
            pass
        else:
            raise AssertionError('Caller programming error must be preserved')
        def driver_fault():
            with s.unit():
                raise psycopg.OperationalError('S1_INJECTED_DRIVER_ERROR')
        self.denied(driver_fault, {'E_DEPENDENCY'})
        require(self.head(s) == original)
        self.mark('S11_schema_and_maintenance', wrongSearchPathDenied=True, repairDenied=True,
                  bodyProgrammingErrorPreserved=True, injectedDriverErrorIsDependency=True)

        broken = self.create()
        broken.conn.execute("UPDATE rt_control SET nonce=%s", ('e' * 32,))
        self.denied(lambda: RA1Store(broken.schema, broken.root), {'E_UNRESOLVED'})
        def broken_read():
            with broken.unit():
                raise AssertionError('Uncertain witness must deny before body')
        self.denied(broken_read, {'E_UNRESOLVED'})
        self.mark('S12_uncertain_witness_retained', schema=broken.schema, root=str(broken.root),
                  mismatchNotRepaired=True)
        return {'actualStorageGroups': 12, 'applicationOperations': 0, 'qaOrModelInvocations': 0,
                'fullRA1AcceptanceCases': 0, 'fullRA1CasesNotRun': 27}
