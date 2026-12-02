"""Guarded publication with anchored original lease and immutable completed receipts."""
import re
from runtime_candidate.application import Application
from runtime_candidate.common import VERSION as PUBLIC_VERSION, Error,canonical,digest,require,sha,strict_json
from runtime_candidate.contracts import safe_run
from runtime_candidate.storage import Jsonb,token_digest,psycopg
from .admission import ReplayOnly
from .acceptance import Acceptance
from .worker_receipt import WorkerReceipt,ReceiptApplication
from .publication_storage import PublicationStore


class PublicationAuthority(WorkerReceipt):
    def __init__(self,store,*,observer=None):
        require(isinstance(store,PublicationStore),'E_VERSION')
        super().__init__(store,observer=observer)

    def worker_read(self,actor,p,deadlines):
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
        return row

    def collector_proof(self,row):
        s=self.store;run=s.run(row['project'],row['run_id']);scope=row['binding']['scope'];offer=self._sealed(row)
        evidence=s.conn.execute('SELECT * FROM rt_executions WHERE project=%s AND run_id=%s AND assignment=%s',
            (row['project'],row['run_id'],row['assignment'])).fetchone()
        require(evidence and evidence['work_accepted'] and self._execution_pin(evidence)==scope['executionPin']
            and evidence['record_digest']==row['binding']['collectorExecutionDigest']
            and sha(s.blobs.get(evidence['record_ref']))==evidence['record_digest'],'E_INTEGRITY')
        catalog,manifest,pin=self._catalog(run,s.snapshot(row['project'],run['snapshot']),row['binding']['fixtureId'])
        require(pin==row['binding']['catalogDigest'] and catalog['derivationDigest']==row['binding']['derivationDigest']
            and canonical(catalog['portDescriptor'])==canonical(scope['capability'])
            and canonical(manifest)==canonical(offer['sourceManifest']),'E_INTEGRITY')

    def _worker_receipt(self,actor,p,deadlines):
        row=self.worker_read(actor,p,deadlines);s=self.store;scope=row['binding']['scope']
        self.phase_integrity(row);require(row['state'] in ('accepted','published'),'E_UNRESOLVED')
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
        self.collector_proof(row)
        value=payload['body']['assessment_digest'];require(type(value) is str and re.fullmatch('[a-f0-9]{64}',value),'E_INTEGRITY')
        return {'assessment_digest':value}


    def lease(self,actor,row,p):
        run=self.store.run(row['project'],row['run_id'])
        anchored=self.store.conn.execute('SELECT * FROM ra1_assignment_provenance WHERE project=%s AND run_id=%s AND attempt_id=%s',
            (row['project'],row['run_id'],row['id'])).fetchone()
        expected=dict(project=row['project'],run_id=row['run_id'],attempt_id=row['id'],assignment=run['assignment'],
            fence=run['fence'],worker=run['worker'],epoch=run['worker_epoch'],lease_digest=run['lease_hash'],
            effect_nonce=run['effect_nonce'],grant_id=run['grant_id'],owner=run['owner'],owner_epoch=run['user_epoch'],
            snapshot=run['snapshot'],config_version=run['config_version'],policy_version=run['policy_version'])
        require(anchored and canonical(anchored)==canonical(expected),'E_INTEGRITY')
        require((p['assignment'],p['fence'],actor['id'],actor['epoch'])==
            (anchored['assignment'],anchored['fence'],anchored['worker'],anchored['epoch']),'E_DENIED')
        require(token_digest(p['lease_token'],'l')==anchored['lease_digest'],'E_AUTH')
        return anchored

    def publication(self,row):
        key=(row['project'],row['run_id'],row['id']);s=self.store
        link=s.conn.execute('SELECT * FROM ra1_publications WHERE project=%s AND run_id=%s AND attempt_id=%s',key).fetchone()
        require(link and row['state']=='published','E_INTEGRITY')
        proof=s.conn.execute('SELECT * FROM ra1_publication_provenance WHERE project=%s AND run_id=%s AND attempt_id=%s',key).fetchone()
        require(proof and canonical(proof)==canonical(link),'E_INTEGRITY')
        payload=strict_json(s.blobs.get(link['payload_ref']))
        accepted=Acceptance.link(self,dict(row,state='accepted'));require(accepted,'E_INTEGRITY')
        report=s.conn.execute('SELECT * FROM rt_reports WHERE project=%s AND run_id=%s',key[:2]).fetchone()
        run=s.run(row['project'],row['run_id'])
        issued=s.conn.execute('SELECT payload FROM ra1_report_provenance WHERE project=%s AND run_id=%s',key[:2]).fetchone()
        events=s.conn.execute("SELECT * FROM rt_events WHERE project=%s AND run_id=%s AND event='report_ready' ORDER BY sequence",key[:2]).fetchall()
        require(digest(payload)==link['digest'] and payload['version']=='ra1-publication-link-1.0.0'
            and payload['offerDigest']==row['offer_digest'] and payload['acceptanceDigest']==link['acceptance_digest']==accepted[0]['digest']
            and payload['requestDigest']==link['request_digest'] and payload['worker']==link['worker']==row['binding']['scope']['worker']
            and payload['epoch']==link['epoch']==row['binding']['scope']['workerEpoch']
            and type(link['attempt_version']) is int and accepted[0]['attempt_version']<link['attempt_version']<=row['version']
            and report and issued and canonical(report)==canonical(issued['payload'])==canonical(payload['report'])
            and report['assessment_digest']==accepted[1]['body']['assessment_digest']
            and report['bundle_digest']==accepted[1]['body']['bundle_digest']
            and run['state']=='completed' and run['lease_expires'] is None and run['effect_state']=='cleaned'
            and (run['version'],run['sequence'])==(payload['runVersion'],payload['sequence'])
            and len(events)==1 and canonical(dict(events[0],created_at=events[0]['created_at'].isoformat()))==canonical(payload['event'])
            and events[0]['sequence']==run['sequence']
            and canonical(events[0]['data'])==canonical({'reportId':report['report_id'],'state':'completed','humanDecision':'pending','stateVersion':run['version']})
            and canonical(payload['result'])==canonical(dict(safe_run(run),reportId=report['report_id'])),'E_INTEGRITY')
        for key in ('private_ref','view_ref'):s.blobs.get(report[key])
        return link,payload,accepted

    def phase_integrity(self,row):
        actual=self.attempt({'project':row['project'],'run_id':row['run_id']})
        if actual['state']=='published':self.publication(actual);return
        for table in ('ra1_publications','ra1_publication_provenance','rt_reports','ra1_report_provenance'):
            require(not self.store.conn.execute('SELECT 1 FROM '+table+' WHERE project=%s AND run_id=%s',
                (row['project'],row['run_id'])).fetchone(),'E_INTEGRITY')
        require(not self.store.conn.execute("SELECT 1 FROM rt_events WHERE project=%s AND run_id=%s AND event='report_ready'",
            (row['project'],row['run_id'])).fetchone() and self.store.run(row['project'],row['run_id'])['state']!='completed','E_INTEGRITY')
        return super().phase_integrity(row)

    def link(self,row):
        self.phase_integrity(row)
        if row['state']=='published':return self.publication(row)[2]
        return super().link(row)

    def _retained(self,row,record):
        if row['state']=='published':
            self.publication(row)
            return super()._retained(dict(row,state='accepted'),record)
        return super()._retained(row,record)

    def _read(self,credential,p,deadlines):
        result=super()._read(credential,p,deadlines);row=self.attempt(p)
        if row['state']=='published':
            self._retained(row,self.publication(row)[2][2]);result['assessmentAccepted']=True;result['candidateAvailable']=False
        return result

    def submit_scope(self,actor,p,deadlines):
        run=self.store.run(p['project'],p['run_id'])
        require((run['worker'],run['worker_epoch'])==(actor['id'],actor['epoch']),'E_DENIED')
        row=self.store.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s',(p['project'],p['run_id'])).fetchone()
        require(row,'E_DENIED');self.lease(actor,row,p)
        row=self.worker_read(actor,{'project':row['project'],'run_id':row['run_id'],'attempt_id':row['id']},deadlines)
        if row['state']!='published':
            self.phase_integrity(row)
            require(row['state']=='accepted','E_UNRESOLVED')
            self.store.assignment(actor,p,deadlines);require(run['state']=='analyzing','E_STALE')
            offer=self._sealed(row);original=self._original_deadline(offer)
            require(row['deadline']<=original,'E_INTEGRITY');deadlines.extend((row['deadline'],original));self._clock(deadlines)
        self.phase_integrity(row);self.collector_proof(row)
        require(row['state'] in ('accepted','published'),'E_UNRESOLVED')
        accepted=self.link(row);require(accepted,'E_UNRESOLVED');self._retained(row,accepted[2])
        require(p['assessment_digest']==accepted[1]['body']['assessment_digest'],'E_CONFLICT')
        return row

    def history_authority(self,actor,row,deadlines):
        super().history_authority(actor,row,deadlines)
        scope=row['binding']['scope'];run=self.store.run(row['project'],row['run_id'])
        require((run['config_version'],run['policy_version'])==(scope['configVersion'],scope['basePolicyVersion']),'E_DENIED')

    def prior_publication(self,row,p):
        if row['state']!='published':return None
        link,payload,_=self.publication(row)
        require(link['request_digest']==digest({'version':PUBLIC_VERSION,**p}),'E_CONFLICT')
        require(payload['body']==dict({k:v for k,v in p.items() if k!='lease_token'},leaseDigest=token_digest(p['lease_token'],'l')),'E_INTEGRITY')
        account=self.store.conn.execute('SELECT * FROM ra1_budget_accounts WHERE project=%s AND run_id=%s AND policy_version=%s',
            (row['project'],row['run_id'],row['policy_version'])).fetchone()
        self._account_integrity(row,account)  # History survives later pending/incident; no new work.
        return payload['result']


class PublicationApplication(ReceiptApplication):
    def __init__(self,schema,root,*,create=False,observer=None):
        self.observer=observer;self.store=PublicationStore(schema,root,create=create)
        self.conn,self.identity,self.blobs=self.store.conn,self.store.identity,self.store.blobs
        self.authority=PublicationAuthority(self.store)

    def _worker(self,op,token,p):
        if op!='worker_submit':return super()._worker(op,token,p)
        require(all(type(v) is (int if k=='fence' else str) for k,v in p.items()),'E_INPUT')
        p=strict_json(canonical(p))  # Independent scalar body, including the separately held lease.
        try:
            with self.store.unit(token,kind='worker',project=p['project']) as (actor,deadlines):
                row=self.authority.submit_scope(actor,p,deadlines);prior=self.authority.prior_publication(row,p)
                if prior is not None:self.authority._last_read(deadlines);raise ReplayOnly(prior)
            self._notify('submit_read_plan')
            with self.store.unit(token,kind='worker',project=p['project'],write=True) as (actor,deadlines):
                row=self.authority.submit_scope(actor,p,deadlines);prior=self.authority.prior_publication(row,p)
                if prior is not None:self.authority._last_read(deadlines);raise ReplayOnly(prior)
                q={'project':row['project'],'run_id':row['run_id'],'attempt_id':row['id']}
                require(self.authority._worker_receipt(actor,q,deadlines)=={'assessment_digest':p['assessment_digest']},'E_INTEGRITY')
                run=self.store.assignment(actor,p,deadlines);require(run['state']=='analyzing','E_STALE')
                offer=self.authority._sealed(row);original=self.authority._original_deadline(offer)
                require(row['deadline']<=original,'E_INTEGRITY');deadlines.extend((row['deadline'],original));self.authority._clock(deadlines)
                accepted=self.authority.link(row);before=(run['version'],run['sequence']);snapshot=self.store.snapshot(row['project'],run['snapshot'])
                result=Application._publish(self,p,run,snapshot)
                self._notify('publication_rows_written')
                current=self.store.run(row['project'],row['run_id'])
                require(current['state']=='completed' and (current['version'],current['sequence'])==(before[0]+1,before[1]+1),'E_INTEGRITY')
                report=self.conn.execute('SELECT * FROM rt_reports WHERE project=%s AND run_id=%s',(row['project'],row['run_id'])).fetchone()
                event=self.conn.execute("SELECT * FROM rt_events WHERE project=%s AND run_id=%s AND event='report_ready'",(row['project'],row['run_id'])).fetchone()
                version=self.conn.execute("UPDATE ra1_attempts SET state='published',version=version+1 WHERE project=%s AND run_id=%s AND id=%s RETURNING version",(row['project'],row['run_id'],row['id'])).fetchone()['version']
                payload=dict(version='ra1-publication-link-1.0.0',offerDigest=row['offer_digest'],acceptanceDigest=accepted[0]['digest'],
                    requestDigest=digest({'version':PUBLIC_VERSION,**p}),worker=actor['id'],epoch=actor['epoch'],
                    body=dict({k:v for k,v in p.items() if k!='lease_token'},leaseDigest=token_digest(p['lease_token'],'l')),
                    report=report,event=dict(event,created_at=event['created_at'].isoformat()),result=result,runVersion=current['version'],sequence=current['sequence'])
                ref=self.blobs.put(canonical(payload))
                self.conn.execute('INSERT INTO ra1_publications VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                    (row['project'],row['run_id'],row['id'],actor['id'],actor['epoch'],payload['requestDigest'],payload['acceptanceDigest'],Jsonb(ref),digest(payload),version))
                self.authority.publication(self.authority.attempt(p))
            return result
        except ReplayOnly as replay:return replay.result
        except (OSError,psycopg.Error):raise Error('E_DEPENDENCY') from None
