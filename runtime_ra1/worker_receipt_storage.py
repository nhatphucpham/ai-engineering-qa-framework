"""S8-A worker receipt foundation, new namespace/profile; prior sources immutable."""
from pathlib import Path
import re
from runtime_candidate.common import Error, digest, require, sha, strict_json
from .acceptance_storage import AcceptanceStore
from .control_storage import ControlStore

ROOT = Path(__file__).resolve().parents[1]
PROFILE = 'ra1-worker-receipt-foundation-1.0.0'
PIN_PATHS = ('runtime_ra1/acceptance_storage.py','runtime_ra1/acceptance_schema.sql','runtime_ra1/acceptance_compatibility.json','runtime_ra1/acceptance.py','runtime_ra1/worker_receipt_storage.py','runtime_ra1/worker_receipt_schema.sql','runtime_ra1/worker_receipt.py')


def compatibility():
    try:
        value = strict_json((Path(__file__).parent / 'worker_receipt_compatibility.json').read_bytes())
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


class WorkerReceiptStore(AcceptanceStore):
    def __init__(self, *args, **kwargs):
        self.worker_receipt_compatibility = compatibility()
        super().__init__(*args, **kwargs)

    def _notify(self, stage):
        ControlStore._notify(self, stage)
        if stage == 'metadata_written':
            self.conn.execute((Path(__file__).parent / 'worker_receipt_schema.sql').read_text(encoding='utf-8'))

    def _metadata(self):
        return dict(super()._metadata(), profile=PROFILE, scope='worker_receipt_only',
                    workerReceiptCompatibilityDigest=digest(self.worker_receipt_compatibility))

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
        require(compatibility() == self.worker_receipt_compatibility, 'E_DEPENDENCY')
        super()._profile()
