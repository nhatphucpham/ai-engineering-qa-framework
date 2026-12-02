"""S7 guarded acceptance foundation, new namespace/profile; prior sources immutable."""
from pathlib import Path
import re
from runtime_candidate.common import Error, digest, require, sha, strict_json
from .handoff_storage import HandoffStore
from .control_storage import ControlStore

ROOT = Path(__file__).resolve().parents[1]
PROFILE = 'ra1-acceptance-foundation-1.0.0'
PIN_PATHS = ('qa_core/__init__.py', 'qa_core/application.py', 'qa_core/contracts.py', 'qa_core/publication.py', 'qa_core/reports.py', 'qa_core/rules.py', 'qa_core/runtime.py', 'runtime_candidate/__init__.py', 'runtime_candidate/application.py', 'runtime_candidate/blobs.py', 'runtime_candidate/checkpoint.py', 'runtime_candidate/checkpoint_cases.py', 'runtime_candidate/common.py', 'runtime_candidate/contracts.py', 'runtime_candidate/crossproject_cases.py', 'runtime_candidate/database.py', 'runtime_candidate/execution_projection.py', 'runtime_candidate/fixed_executor.py', 'runtime_candidate/fixture_import.py', 'runtime_candidate/fresh_fixture.py', 'runtime_candidate/integration_cases.py', 'runtime_candidate/lifecycle_cases.py', 'runtime_candidate/lineage.py', 'runtime_candidate/linux_input_guard.py', 'runtime_candidate/process_cases.py', 'runtime_candidate/publication.py', 'runtime_candidate/readside.py', 'runtime_candidate/resume_completed.py', 'runtime_candidate/run_fresh.py', 'runtime_candidate/run_integration.py', 'runtime_candidate/schema.sql', 'runtime_candidate/scope_cases.py', 'runtime_candidate/storage.py', 'runtime_candidate/test_checkpoint.py', 'runtime_candidate/test_execution_projection.py', 'runtime_candidate/test_fixed_executor.py', 'runtime_candidate/test_fresh_fixture.py', 'runtime_candidate/test_native_handoff.py', 'runtime_candidate/test_publication.py', 'runtime_candidate/test_readside.py', 'runtime_candidate/test_transport.py', 'runtime_candidate/transport.py', 'runtime_ra1/acceptance.py', 'runtime_ra1/acceptance_schema.sql', 'runtime_ra1/acceptance_storage.py', 'runtime_ra1/handoff.py', 'runtime_ra1/handoff_compatibility.json', 'runtime_ra1/handoff_schema.sql', 'runtime_ra1/handoff_storage.py', 'schemas/qa-assessment-v1.schema.json', 'schemas/qa-assessment-v2.schema.json', 'schemas/qa-contract-v2.schema.json', 'schemas/qa-offline-report-v1.schema.json', 'schemas/qa-prepared-report-v1.schema.json', 'schemas/qa-publication-package-v1.schema.json', 'schemas/qa-runtime-report-v1.schema.json', 'spikes/hc1/HOST-INSTRUCTIONS.md')


def compatibility():
    try:
        value = strict_json((Path(__file__).parent / 'acceptance_compatibility.json').read_bytes())
        require(isinstance(value, dict) and set(value) == {'version', 'files'} and value['version'] == PROFILE
                and isinstance(value['files'], dict) and set(value['files']) == set(PIN_PATHS), 'E_DEPENDENCY')
        for name, pin in value['files'].items():
            require(type(pin) is str and re.fullmatch('[a-f0-9]{64}', pin)
                    and sha((ROOT / name).read_bytes()) == pin, 'E_DEPENDENCY')
        return value
    except Error:
        raise
    except (OSError, ValueError, TypeError, KeyError):
        raise Error('E_DEPENDENCY') from None


class AcceptanceStore(HandoffStore):
    def __init__(self, *args, **kwargs):
        self.acceptance_compatibility = compatibility()
        super().__init__(*args, **kwargs)

    def _notify(self, stage):
        ControlStore._notify(self, stage)
        if stage == 'metadata_written':
            self.conn.execute((Path(__file__).parent / 'acceptance_schema.sql').read_text(encoding='utf-8'))

    def _metadata(self):
        return dict(super()._metadata(), profile=PROFILE, scope='acceptance_only',
                    acceptanceCompatibilityDigest=digest(self.acceptance_compatibility))

    def _ready_marker(self):
        return dict(super()._ready_marker(), profile=PROFILE)

    def _bootstrap(self):
        try:
            marker = strict_json((self.root / 'ra1-bootstrap.json').read_bytes())
            require(isinstance(marker, dict) and set(marker) == {'profile', 'schema', 'phase', 'instance', 'metadataDigest'}
                    and marker['profile'] == PROFILE and marker['schema'] == self.schema and marker['phase'] == 'ready'
                    and isinstance(marker['instance'], str) and re.fullmatch('[a-f0-9]{32}', marker['instance'])
                    and isinstance(marker['metadataDigest'], str) and re.fullmatch('[a-f0-9]{64}', marker['metadataDigest']),
                    'E_UNRESOLVED')
            return marker
        except (OSError, ValueError, TypeError, KeyError):
            raise Error('E_UNRESOLVED') from None

    def _profile(self):
        require(compatibility() == self.acceptance_compatibility, 'E_DEPENDENCY')
        super()._profile()
        rows=self.conn.execute("SELECT c.relname,k.contype,count(*) AS n FROM pg_catalog.pg_constraint k JOIN pg_catalog.pg_class c ON c.oid=k.conrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relname=ANY(%s) AND k.contype IN ('p','f','u','c') GROUP BY c.relname,k.contype", (self.schema,['ra1_acceptances','ra1_acceptance_provenance'])).fetchall()
        require({(x['relname'],x['contype']):x['n'] for x in rows}=={('ra1_acceptances','p'):1,('ra1_acceptances','f'):1,('ra1_acceptance_provenance','p'):1,('ra1_acceptance_provenance','f'):1},'E_INTEGRITY')
