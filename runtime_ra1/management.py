"""Three private control operations, no HTTP/listener/reasoning pipeline."""
from contextlib import contextmanager
import secrets

from runtime_candidate.common import Error, digest, require, strict_json
from runtime_candidate.storage import Denied, Jsonb, token_digest, psycopg
from .wire import VERSION, decode
from .control_storage import ControlStore

OPERATIONS = frozenset(('gateway_enroll', 'gateway_revoke', 'policy_set'))


class Management:
    """Trusted caller owns the in-process secret reply; never serialize to public logs."""
    def __init__(self, store):
        require(isinstance(store, ControlStore), 'E_VERSION')
        self.store = store

    def dispatch_authority(self, token, raw):
        op = None
        try:
            parsed = strict_json(raw, 65536)
            candidate = parsed.get('operation') if isinstance(parsed, dict) else None
            op = candidate if isinstance(candidate, str) and candidate in OPERATIONS else None
            request = decode(raw)
            require(request['operation'] in OPERATIONS, 'E_INPUT')
            op, params = request['operation'], request['params']
            token_digest(token, 'a')  # None is never an administrative bootstrap audience.
            with self.store.unit(token, write=True) as (actor, deadlines):
                result = self._apply(op, actor, params, deadlines)
            return {'version': VERSION, 'operation': op, 'ok': True, 'result': result}
        except (Error, Denied) as exc:
            code = exc.code
        except psycopg.errors.UniqueViolation:
            code = 'E_CONFLICT'
        except (psycopg.OperationalError, psycopg.InterfaceError):
            code = 'E_DEPENDENCY'
        except OSError:
            code = 'E_DEPENDENCY'
        except psycopg.Error:
            code = 'E_INTEGRITY'
        return {'version': VERSION, 'operation': op, 'ok': False, 'error': {'code': code}}

    def _apply(self, op, actor, p, deadlines):
        store, conn = self.store, self.store.conn
        if op == 'gateway_enroll':
            store.identity.admin(actor)
            for project in p['projects']:
                store.config(actor, project, 'config')
            credential = 'g.' + secrets.token_urlsafe(32)
            conn.execute('INSERT INTO ra1_gateways VALUES(%s,1,%s,true)', (p['gateway_id'], Jsonb(p['projects'])))
            conn.execute("INSERT INTO ra1_gateway_credentials VALUES(%s,%s,1,clock_timestamp()+interval '30 minutes')",
                         (token_digest(credential, 'g'), p['gateway_id']))
            return {'gateway_id': p['gateway_id'], 'epoch': 1, 'credential': credential}
        if op == 'gateway_revoke':
            store.identity.admin(actor)
            row = conn.execute('SELECT * FROM ra1_gateways WHERE id=%s', (p['gateway_id'],)).fetchone()
            require(row is not None, 'E_DENIED')
            require(row['epoch'] == p['expected_epoch'] and row['enabled'], 'E_STALE')
            epoch = row['epoch'] + 1
            conn.execute('UPDATE ra1_gateways SET epoch=%s,enabled=false WHERE id=%s', (epoch, p['gateway_id']))
            return {'gateway_id': p['gateway_id'], 'epoch': epoch, 'enabled': False}
        config, _ = store.config(actor, p['project'], 'config')
        require(config['config_version'] == p['expected_config'], 'E_STALE')
        policy = p['policy']
        require(policy['base_policy_version'] == config['policy_version'], 'E_STALE')
        require(config['payload']['outboundProviders'] == [], 'E_DENIED')
        head = conn.execute('SELECT version FROM ra1_policy_heads WHERE project=%s', (p['project'],)).fetchone()
        previous = head['version'] if head else 0
        require(previous == p['expected_ra_policy'], 'E_STALE')
        self._policy_scope(config, p['project'], policy)
        version = previous + 1
        conn.execute('INSERT INTO ra1_policies VALUES(%s,%s,%s,%s,%s,%s)',
                     (p['project'], version, config['config_version'], config['policy_version'], Jsonb(policy), digest(policy)))
        conn.execute('''INSERT INTO ra1_policy_heads VALUES(%s,%s)
            ON CONFLICT(project) DO UPDATE SET version=EXCLUDED.version''', (p['project'], version))
        return {'project': p['project'], 'ra_policy_version': version}

    def _policy_scope(self, config, project, policy):
        conn = self.store.conn
        require(set(policy['source_ids']) <= set(config['payload']['sourceIds']), 'E_DENIED')
        for aid in policy['source_ids']:
            approval = conn.execute('SELECT * FROM ra1_source_approvals WHERE project=%s AND id=%s', (project, aid)).fetchone()
            sources = conn.execute('SELECT ref,classification,revision FROM rt_sources WHERE project=%s AND id=%s', (project, aid)).fetchall()
            require(approval and sources and approval['derivation_profile'] == policy['derivation_profile'], 'E_DENIED')
            expected_ref = {'sha256': approval['sha256'], 'byteLength': approval['byte_length']}
            require(all(r['classification'] == 'safe_source' and r['ref'] == expected_ref
                        and r['revision'] == approval['revision'] for r in sources), 'E_DENIED')
            self.store.blobs.get(expected_ref)  # Independently retained exact bytes, not IDs alone.
        for port in policy['ports']:
            approved = conn.execute('''SELECT response_models,require_model_echo,derivation_profile
                FROM ra1_capabilities WHERE project=%s AND port=%s AND route_selector=%s
                AND model_selector=%s AND enrollment_selector=%s''',
                (project, port['port'], port['route_selector'], port['model_selector'], port['enrollment_selector'])).fetchone()
            require(approved and approved['response_models'] == port['response_models']
                    and approved['require_model_echo'] is port['require_model_echo']
                    and approved['derivation_profile'] == policy['derivation_profile'], 'E_DENIED')

    @contextmanager
    def gateway_unit(self, credential, project):
        """Internal composition primitive; no caller callback/DB handle on the wire."""
        with self.store.unit(token=None) as (_, deadlines):
            row = self.store.conn.execute('''SELECT g.*,c.expires FROM ra1_gateways g JOIN ra1_gateway_credentials c
                ON (g.id,g.epoch)=(c.gateway,c.epoch) WHERE c.digest=%s AND g.enabled
                AND c.expires>clock_timestamp()''', (token_digest(credential, 'g'),)).fetchone()
            require(row is not None and project in row['projects'], 'E_AUTH')
            deadlines.append(row['expires'])
            config = self.store.conn.execute('''SELECT p.*,c.payload FROM rt_projects p JOIN rt_configs c
                ON (p.project,p.config_version)=(c.project,c.version) JOIN projects i ON i.id=p.project
                WHERE p.project=%s AND i.enabled''', (project,)).fetchone()
            require(config and config['enabled'] and config['payload']['enabled']
                    and config['payload']['outboundProviders'] == [], 'E_DENIED')
            policy = self.store.conn.execute('''SELECT p.* FROM ra1_policy_heads h JOIN ra1_policies p
                ON (h.project,h.version)=(p.project,p.version) WHERE h.project=%s''', (project,)).fetchone()
            require(policy and policy['payload']['enabled'] and policy['base_config'] == config['config_version']
                    and policy['base_policy'] == config['policy_version']
                    and policy['digest'] == digest(policy['payload']), 'E_DENIED')
            self._policy_scope(config, project, policy['payload'])
            yield row, config
