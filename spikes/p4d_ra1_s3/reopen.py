"""New process receives no original receiver; metadata replay only."""
import json
import sys
from runtime_candidate.common import strict_json
from runtime_ra1.intent_storage import IntentStore
from runtime_ra1.admission import Admission


def main():
    value = strict_json(sys.stdin.buffer.read(65537), 65536)
    store = IntentStore(value['schema'], value['root'])
    try:
        result = Admission(store).dispatch_authority(value['credential'],
            __import__('runtime_candidate.common', fromlist=['canonical']).canonical(
                {'version': 'ra1-authority-1.0.0', 'operation': 'reasoning_admit', 'params': value['body']}))
        print(json.dumps(result))
    finally:
        store.close()


if __name__ == '__main__':
    main()
