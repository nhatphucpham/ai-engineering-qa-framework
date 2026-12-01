"""New process can replay claim metadata, never recover the old private handle."""
import json
import sys
from runtime_candidate.common import canonical, strict_json, require
from runtime_ra1.release_storage import ReleaseStore
from runtime_ra1.release import Release


def main():
    value = strict_json(sys.stdin.buffer.read(65537), 65536)
    store = ReleaseStore(value['schema'], value['root'])
    try:
        service = Release(store)
        result, capability = service.claim_driver(value['credential'], canonical({
            'version': 'ra1-authority-1.0.0', 'operation': 'reasoning_release_claim', 'params': value['claim']}),
            receiver=service.new_receiver())
        require(capability is None)
        print(json.dumps(result))
    finally:
        store.close()


if __name__ == '__main__':
    main()
