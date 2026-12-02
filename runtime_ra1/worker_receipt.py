"""Assigned-worker accepted digest acquisition only; publication remains closed."""
import re
from runtime_candidate.common import Error, canonical, digest, require, sha, strict_json
from runtime_candidate.storage import Denied, psycopg
from .acceptance import Acceptance, GuardedApplication
from .admission import ReplayOnly, SAFE_CODES
from .worker_receipt_storage import WorkerReceiptStore
from .wire import VERSION, decode


class WorkerReceipt(Acceptance):
    def __init__(self,store,*,observer=None):
        require(isinstance(store,WorkerReceiptStore),'E_VERSION')
        super().__init__(store,observer=observer)

    def _worker_receipt(self,actor,p,deadlines):
        s=self.store;run=s.run(p['project'],p['run_id'])
        require((run['worker'],run['worker_epoch'])==(actor['id'],actor['epoch']),'E_DENIED')
        row=self.attempt(p);offer=self._sealed(row);scope=row['binding']['scope']
        require(row['id']==p['attempt_id'],'E_DENIED')
        require((actor['id'],actor['epoch'])==(scope['worker'],scope['workerEpoch']),'E_DENIED')
        require((run['worker'],run['worker_epoch'])==(actor['id'],actor['epoch'])
            and (run['assignment'],run['fence'],run['effect_nonce'])==(offer['assignment'],offer['fence'],offer['effectNonce'])
            and (scope['grant'],scope['owner'],scope['ownerEpoch'],scope['worker'],scope['workerEpoch'])==
                (run['grant_id'],run['owner'],run['user_epoch'],run['worker'],run['worker_epoch'])
            and run['snapshot']==row['binding']['snapshot'],'E_DENIED')
        actual={k:row[k] for k in ('project','run_id','assignment','gateway','gateway_epoch','policy_version')}
        expected={'project':scope['project'],'run_id':scope['run'],'assignment':offer['assignment'],
            'gateway':scope['gateway'],'gateway_epoch':scope['gatewayEpoch'],'policy_version':scope['raPolicyVersion']}
        require(canonical(actual)==canonical(expected),'E_INTEGRITY')
        g=s.conn.execute('''SELECT g.*,max(c.expires) AS expires FROM ra1_gateways g JOIN ra1_gateway_credentials c
            ON (g.id,g.epoch)=(c.gateway,c.epoch) WHERE g.id=%s AND g.enabled
            AND c.expires>clock_timestamp() GROUP BY g.id''',(scope['gateway'],)).fetchone()
        config=s.conn.execute('''SELECT p.*,c.payload,i.enabled AS identity_enabled FROM rt_projects p JOIN rt_configs c
            ON (p.project,p.config_version)=(c.project,c.version) JOIN projects i ON i.id=p.project WHERE p.project=%s''',(row['project'],)).fetchone()
        policy=s.conn.execute('''SELECT p.* FROM ra1_policy_heads h JOIN ra1_policies p
            ON (h.project,h.version)=(p.project,p.version) WHERE h.project=%s''',(row['project'],)).fetchone()
        require(g and g['epoch']==scope['gatewayEpoch'] and row['project'] in g['projects']
            and config and config['identity_enabled'] and config['enabled'] and config['payload']['enabled']
            and config['payload']['outboundProviders']==[] and policy and policy['version']==row['policy_version']
            and policy['base_config']==config['config_version'] and policy['base_policy']==config['policy_version']
            and policy['payload']['enabled'] and digest(policy['payload'])==policy['digest'],'E_DENIED')
        expected_base=[scope['configVersion'],scope['basePolicyVersion']]
        require(all(canonical(pair)==canonical(expected_base) for pair in (
            [config['config_version'],config['policy_version']],[run['config_version'],run['policy_version']],
            [policy['base_config'],policy['base_policy']],[offer['policyPin']['configVersion'],offer['policyPin']['policyVersion']],
            [offer['target']['projectConfigVersion'],offer['target']['dataPolicyVersion']])),'E_DENIED')
        deadlines.append(g['expires']);self.management._policy_scope(config,row['project'],policy['payload'])
        require(canonical(scope['capability']) in [canonical(v) for v in policy['payload']['ports']]
            and scope['derivationProfile']==policy['payload']['derivation_profile']
            and {v['artifactId'] for v in offer['sourceManifest'] if v['classification']=='safe'}<=set(policy['payload']['source_ids']),'E_DENIED')
        self._receipt_authority(g,policy,p,deadlines)
        self.phase_integrity(row);require(row['state']=='accepted','E_UNRESOLVED')
        checked=self.link(row);require(checked,'E_UNRESOLVED');link,payload,record=checked
        self._retained(row,record)
        account=s.conn.execute('SELECT * FROM ra1_budget_accounts WHERE project=%s AND run_id=%s AND policy_version=%s',
            (row['project'],row['run_id'],row['policy_version'])).fetchone()
        _,ledger=self._account_integrity(row,account)
        require(canonical({k:account[k] for k in scope['accountPin']})==canonical(scope['accountPin']),'E_INTEGRITY')
        require(ledger['status']=='reconciled' and not account['incident'] and not row['intent_open'],'E_UNRESOLVED')
        for table in ('ra1_usage_observations','ra1_response_observations'):
            pending=s.conn.execute('SELECT count(*) AS n FROM '+table+' WHERE project=%s AND run_id=%s AND attempt_id=%s AND NOT consumed',
                (row['project'],row['run_id'],row['id'])).fetchone()['n']
            require(not pending,'E_UNRESOLVED')
        evidence=s.conn.execute('SELECT * FROM rt_executions WHERE project=%s AND run_id=%s AND assignment=%s',
            (row['project'],row['run_id'],row['assignment'])).fetchone()
        require(evidence and evidence['work_accepted'] and self._execution_pin(evidence)==scope['executionPin']
            and evidence['record_digest']==row['binding']['collectorExecutionDigest']
            and sha(s.blobs.get(evidence['record_ref']))==evidence['record_digest'],'E_INTEGRITY')
        catalog,manifest,pin=self._catalog(run,s.snapshot(row['project'],run['snapshot']),row['binding']['fixtureId'])
        require(pin==row['binding']['catalogDigest'] and catalog['derivationDigest']==row['binding']['derivationDigest']
            and canonical(catalog['portDescriptor'])==canonical(scope['capability'])
            and canonical(manifest)==canonical(offer['sourceManifest']),'E_INTEGRITY')
        value=payload['body']['assessment_digest'];require(type(value) is str and re.fullmatch('[a-f0-9]{64}',value),'E_INTEGRITY')
        return {'assessment_digest':value}

    def dispatch_authority(self,credential,raw,*,receiver=None,channel=None):
        try:
            parsed=strict_json(raw,65536)
            if not isinstance(parsed,dict) or parsed.get('operation')!='reasoning_worker_receipt':
                return super().dispatch_authority(credential,raw,receiver=receiver,channel=channel)
        except Error:return super().dispatch_authority(credential,raw,receiver=receiver,channel=channel)
        op='reasoning_worker_receipt'
        try:
            request=decode(raw);p=request['params']
            with self.store.unit(credential,kind='worker',project=p['project']) as (actor,deadlines):
                result=self._worker_receipt(actor,p,deadlines)
                self._last_read(deadlines);raise ReplayOnly(result)
        except ReplayOnly as replay:return {'version':VERSION,'operation':op,'ok':True,'result':replay.result}
        except (Error,Denied) as exc:code=exc.code if exc.code in SAFE_CODES else 'E_INTEGRITY'
        except (OSError,psycopg.OperationalError,psycopg.InterfaceError):code='E_DEPENDENCY'
        except (psycopg.Error,ValueError,TypeError,KeyError,RuntimeError,StopIteration):code='E_INTEGRITY'
        return {'version':VERSION,'operation':op,'ok':False,'error':{'code':code}}


class ReceiptApplication(GuardedApplication):
    def __init__(self,schema,root,*,create=False,observer=None):
        self.observer=observer;self.store=WorkerReceiptStore(schema,root,create=create)
        self.conn,self.identity,self.blobs=self.store.conn,self.store.identity,self.store.blobs
        self.authority=WorkerReceipt(self.store)
