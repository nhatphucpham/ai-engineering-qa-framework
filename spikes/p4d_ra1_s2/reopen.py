"""Read private bootstrap context via stdin; emit no credential or content."""
import json
import sys
from runtime_ra1.control_storage import ControlStore
from runtime_ra1.management import Management


def main():
    raw = sys.stdin.buffer.read(65537)
    from runtime_candidate.common import strict_json, require
    value = strict_json(raw, 65536)
    require(isinstance(value, dict) and set(value) == {'schema', 'root', 'credential', 'project'})
    store = ControlStore(value['schema'], value['root'])
    try:
        with Management(store).gateway_unit(value['credential'], value['project']) as (actor, _):
            result = {'gateway': actor['id'], 'epoch': actor['epoch']}
        print(json.dumps(result))
    finally:
        store.close()


if __name__ == '__main__':
    main()
