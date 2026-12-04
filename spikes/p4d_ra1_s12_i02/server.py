"""Owned child server and closed host-private JSON control pipe. No network operator route."""
from pathlib import Path
from copy import deepcopy
import os
import runpy
from threading import Thread

from runtime_candidate.application import Application
from runtime_candidate.common import canonical, digest, require, sha, strict_json
from runtime_candidate.storage import Jsonb
from runtime_ra1.read_delivery import ReadApplication
from runtime_ra1.integration_authority import IntegrationAuthority
from runtime_ra1.transport import serve
from spikes.p4d_rc1.contracts import response_contract
from spikes.p4d_ra1_s5b.cases import Cases as ResponseCases
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
PROJECT = 'ra1Project'
SCOPE = {'project': PROJECT, 'run_id': 'ra1Run', 'attempt_id': 'attemptA'}
DERIVATION = 'ra1-fixed-authored-outcome-1'


def register(app, port):
    """Only immutable pre-intake inputs/catalog; no assignment or execution/outcome rows."""
    s = app.store
    f = runpy.run_path(str(ROOT / 'docs/ra1-design/corpus_probe.py'))['build']()
    with s.unit():
        require(s.conn.execute('SELECT count(*) AS n FROM rt_runs').fetchone()['n'] == 0, 'E_CONFLICT')
        config = s.conn.execute('SELECT * FROM rt_projects WHERE project=%s', (PROJECT,)).fetchone()
        require((config['config_version'], config['policy_version']) == (1, 1), 'E_STALE')
    registered = app.register_snapshot(PROJECT, 'ra1Snapshot', 'repo_task', f['projected']['bundle'],
                                      sources=f['sources'], mode='imported')
    stale_bundle = deepcopy(f['projected']['bundle'])
    stale_bundle['runs'][0].update(projectConfigVersion=1, dataPolicyVersion=1)
    stale_bundle['projects'][0]['configVersion'] = 1
    stale_bundle['projects'][0]['dataPolicy']['version'] = 1
    stale = app.register_snapshot(PROJECT, 'staleSnapshot', 'repo_task', stale_bundle,
                                  sources=f['sources'], mode='imported')
    safe = sorted(a['id'] for a in f['job']['artifacts'])
    desc = {'port': port, 'route_selector': 'fixtureRoute', 'model_selector': 'fixtureModel',
            'enrollment_selector': 'fixtureEnrollment', 'response_models': ['fixtureModel'],
            'require_model_echo': port != 'local_host'}
    manifest = [{'artifactId': aid, 'revision': revision, 'sha256': sha(raw), 'bytes': len(raw),
        'classification': 'safe' if aid in safe else 'restricted', 'lineageIds': [] if aid in safe else safe}
        for aid, (raw, _, revision) in sorted(f['sources'].items())]
    proof = {'version': 'ra1-closed-authored-derivation-1.0.0', 'project': PROJECT, 'snapshot': 'ra1Snapshot',
        'target': f['target'], 'sourceManifest': manifest, 'rawRecordSha256': f['collector']['rawRecordSha256'],
        'jobDigest': digest(f['job']), 'responseContractDigest': digest(response_contract(f['job'])),
        'fieldOrigins': {key: ('approved_safe_source_bytes' if key == 'artifacts' else 'approved_requirement_fields'
            if key == 'selectedCriteria' else 'closed_authored_outcomes' if key == 'observations'
            else 'closed_authored_frame_or_profile') for key in f['job']}, 'derivationProfile': DERIVATION}
    catalog = {'port': port, 'portDescriptor': desc, 'job': f['job'], 'jobDigest': digest(f['job']),
        'rawRecordSha256': f['collector']['rawRecordSha256'], 'expectedBundleDigest': registered['inputDigest'],
        'assessor': 'assessorA', 'reservation': [10, 20], 'derivationDigest': digest(proof)}
    with s.unit(write=True):
        s.conn.execute('INSERT INTO ra1_capabilities VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
            (PROJECT, port, desc['route_selector'], desc['model_selector'], desc['enrollment_selector'],
             Jsonb(desc['response_models']), desc['require_model_echo'], DERIVATION))
        for aid in safe:
            raw, _, revision = f['sources'][aid]
            s.conn.execute('INSERT INTO ra1_source_approvals VALUES(%s,%s,%s,%s,%s,%s)',
                           (PROJECT, aid, sha(raw), len(raw), revision, DERIVATION))
        s.conn.execute('INSERT INTO ra1_fixture_catalog VALUES(%s,%s,%s,%s)',
                       (PROJECT, 'ra1Fixture', Jsonb(catalog), digest(catalog)))
        s.conn.execute('INSERT INTO ra1_derivation_registry VALUES(%s,%s,%s,%s)',
                       (PROJECT, 'ra1Fixture', Jsonb(proof), digest(proof)))
    policy = {'mode': 'authored_fixture', 'network': 'disabled', 'enabled': True, 'base_policy_version': 2,
        'source_ids': safe, 'ports': [desc], 'budget': {'input_bound': 100, 'output_bound': 100,
        'attempt_seconds': 60, 'max_invocations': 1, 'max_submissions': 1, 'max_response_bytes': 65536},
        'derivation_profile': DERIVATION}
    return dict(registered=registered, stale=stale, sourceIds=safe, policy=policy, collector=f['collector'],
                fixtureJobId=f['job']['jobId'], rawRecordSha256=catalog['rawRecordSha256'])


def observe(app, admin):
    s = app.store
    with s.unit(admin) as (actor, deadlines):
        require(actor['admin'], 'E_DENIED')
        counts = {table: s.conn.execute('SELECT count(*) AS n FROM ' + table).fetchone()['n'] for table in
            ('rt_intakes', 'rt_runs', 'rt_executions', 'rt_assessments', 'rt_reports', 'ra1_attempts',
             'ra1_acceptances', 'ra1_publications', 'ra1_response_records', 'ra1_response_observations',
             'ra1_release_claims', 'ra1_sink_receipts', 'ra1_response_enrollments', 'ra1_usage_ledger')}
        run = s.conn.execute('''SELECT state,version,assignment,fence,effect_nonce,effect_state,incident,
            config_version,policy_version,claim_scheduler,worker FROM rt_runs WHERE project=%s AND id=%s''',
            (PROJECT, SCOPE['run_id'])).fetchone()
        events = [dict(r) for r in s.conn.execute('SELECT event,data FROM rt_events WHERE project=%s AND run_id=%s ORDER BY sequence',
                                                (PROJECT, SCOPE['run_id'])).fetchall()]
        nonce = s.conn.execute('SELECT nonce FROM rt_control').fetchone()['nonce']
        account = s.conn.execute('SELECT input_reserved,output_reserved,input_consumed,output_consumed,incident FROM ra1_budget_accounts').fetchone()
        accepted = s.conn.execute('SELECT record_digest,work_accepted,collector FROM rt_executions').fetchone()
        proofs = {}
        for table, columns in {
            'ra1_attempts': 'project,run_id,id,assignment,owner,offer_digest,state,version,intent_open',
            'ra1_release_claims': 'release_id,owner,frame_sha256,frame_bytes',
            'ra1_sink_receipts': 'receipt_id,release_id,payload,digest',
            'ra1_response_enrollments': 'id,release_id,owner,offer_digest,sink_digest,digest',
            'ra1_response_observations': 'id,enrollment_id,source_digest,consumed',
            'ra1_acceptances': 'assessor,request_digest,record_digest,digest',
            'ra1_response_records': 'observation_id,digest,state',
            'ra1_publications': 'worker,acceptance_digest',
            'rt_assessments': 'assignment,fence,assessment_digest,bundle_digest,execution_digest,assessor',
            'rt_reports': 'report_id,assessment_digest,bundle_digest'
        }.items():
            value = s.conn.execute('SELECT ' + columns + ' FROM ' + table + ' WHERE project=%s AND run_id=%s',
                                   (PROJECT, SCOPE['run_id'])).fetchone()
            proofs[table] = dict(value) if value else None
        now = s.conn.execute('SELECT clock_timestamp() AS at').fetchone()['at'].isoformat()
        app.authority._last_read(deadlines)
        return {'counts': counts, 'run': dict(run) if run else None, 'events': events,
                'nonce': nonce, 'account': dict(account) if account else None,
                'execution': dict(accepted) if accepted else None, 'proofs': proofs, 'observedAt': now}


def child(pipe, unused, bootstrap):
    """Only inherited owned endpoints; closed byte messages, never control-message pickle."""
    unused.close()
    server = app = thread = None
    try:
        for name, pin in bootstrap['pins'].items():
            require(sha((ROOT / name).read_bytes()) == pin, 'E_DEPENDENCY')
        require(bootstrap['fixturePort'] in ('local_host', 'openai', 'anthropic'), 'E_INPUT')
        app = ReadApplication(bootstrap['schema'], Path(bootstrap['root']))
        app.authority = IntegrationAuthority(app.store, app)
        server = serve(app, Path(bootstrap['cert']), Path(bootstrap['key']))
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02})
        thread.start()
        pipe.send_bytes(canonical({'ok': True, 'pid': os.getpid(), 'port': server.server_address[1]}))
        registered = None
        while pipe.poll(90):
            raw = pipe.recv_bytes(65536)
            message = strict_json(raw)
            require(isinstance(message, dict) and set(message) == {'version', 'op', 'admin', 'gateway'}
                    and message['version'] == 'ra1-i02-control-1', 'E_INPUT')
            op, admin, gateway = message['op'], message['admin'], message['gateway']
            require(op in ('register', 'enroll', 'fund', 'observe', 'release', 'response', 'stop'), 'E_INPUT')
            # Authenticate every host-private control. Normal reads may advance identity serial only.
            with app.store.unit(admin) as (actor, deadlines):
                require(actor['admin'], 'E_DENIED')
                app.authority._last_read(deadlines)
            if op == 'register':
                require(registered is None, 'E_CONFLICT')
                registered = register(app, bootstrap['fixturePort']); result = registered
            elif op == 'enroll':
                result = server.runtime.operator_enroll_gateway(admin, {'gateway_id': 'gatewayA', 'projects': [PROJECT]})
                require(result['ok'], 'E_UNRESOLVED'); result = result['result']
            elif op == 'fund':
                with app.store.unit(write=True):
                    run = app.store.run(PROJECT, SCOPE['run_id'])
                    require(run['state'] == 'queued', 'E_STALE')
                    app.conn.execute('''INSERT INTO ra1_budget_accounts(project,run_id,policy_version,input_capacity,output_capacity)
                        VALUES(%s,%s,1,30,40)''', (PROJECT, SCOPE['run_id']))
                result = {'funded': True}
            elif op == 'observe': result = observe(app, admin)
            elif op == 'release': result = server.runtime.operator_release(gateway, SCOPE)
            elif op == 'response':
                # Frozen positive response derives only from the admitted original offer, never supplied JSON.
                helper = object.__new__(ResponseCases)
                helper.base = SimpleNamespace(ports={bootstrap['fixturePort']: registered['policy']['ports'][0]})
                context = SimpleNamespace(s=app.store, run=SCOPE['run_id'])
                with app.store.unit(): event = helper.event(context)
                result = server.runtime.operator_response(admin, gateway, SCOPE, event)
            else:
                server.shutdown(); server.server_close(); thread.join(6)
                require(not thread.is_alive(), 'E_UNRESOLVED')
                result = {'stopped': True, 'pid': os.getpid(), 'outcomes': server.runtime.outcomes}
                server = app = thread = None
                pipe.send_bytes(canonical({'ok': True, 'result': result})); return
            pipe.send_bytes(canonical({'ok': True, 'result': result}))
        raise TimeoutError('Owned controller absent')
    except BaseException as exc:
        try: pipe.send_bytes(canonical({'ok': False, 'error': getattr(exc, 'code', type(exc).__name__)}))
        except (OSError, EOFError): pass
    finally:
        if server is not None:
            server.shutdown(); server.server_close()
            if thread is not None: thread.join(6)
        elif app is not None: app.close()
        pipe.close()
