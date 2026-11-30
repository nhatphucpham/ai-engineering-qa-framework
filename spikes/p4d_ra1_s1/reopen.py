"""Independent process reopen; outputs bounded storage metadata only."""
import json
import sys

from runtime_ra1.storage import RA1Store, PROFILE


def main():
    if len(sys.argv) != 3:
        raise SystemExit(2)
    store = RA1Store(sys.argv[1], sys.argv[2])
    try:
        with store.unit():
            row = store.conn.execute('SELECT nonce FROM rt_control').fetchone()
            result = {'nonce': row['nonce'], 'instance': store.instance, 'profile': PROFILE}
        print(json.dumps(result))
    finally:
        store.close()


if __name__ == '__main__':
    main()
