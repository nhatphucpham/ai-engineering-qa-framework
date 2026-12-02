"""Guarded normal assessor acceptance; worker publication/content profiles stay closed."""
from contextlib import contextmanager
from runtime_candidate.application import Application
from runtime_candidate.common import VERSION as PUBLIC_VERSION, Error, canonical, digest, require, sha, strict_json
from runtime_candidate.storage import Denied, Jsonb, psycopg
from .admission import ReplayOnly
from .handoff import Handoff
from .acceptance_storage import AcceptanceStore


class Acceptance(Handoff):
    def __init__(self,store,*,observer=None):
        require(isinstance(store,AcceptanceStore),'E_VERSION')
        super().__init__(store,observer=observer)

    def attempt(self,p):
        row=self.store.conn.execute('SELECT * FROM ra1_attempts WHERE project=%s AND run_id=%s',
            (p['project'],p['run_id'])).fetchone()
        require(row,'E_DENIED');self._sealed(row)
        return row

    def link(self,row):
        conn=self.store.conn;key=(row['project'],row['run_id'],row['id'])
        link=conn.execute('SELECT * FROM ra1_acceptances WHERE project=%s AND run_id=%s AND attempt_id=%s',key).fetchone()
        if link is None:return None
        proof=conn.execute('SELECT * FROM ra1_acceptance_provenance WHERE project=%s AND run_id=%s AND attempt_id=%s',key).fetchone()
        require(proof and canonical(proof)==canonical(link),'E_INTEGRITY')
        payload=strict_json(self.store.blobs.get(link['payload_ref']))
        require(digest(payload)==link['digest'] and payload['version']=='ra1-acceptance-link-1.0.0'
            and payload['offerDigest']==row['offer_digest'] and payload['requestDigest']==link['request_digest']
            and payload['recordDigest']==link['record_digest']
            and (link['assessor'],link['epoch'])==(row['binding']['scope']['assessor'],row['binding']['scope']['assessorEpoch'])
            and digest(payload['body'])==link['request_digest'] and row['state']=='accepted'
            and type(link['attempt_version']) is int and 1<link['attempt_version']<=row['version'],'E_INTEGRITY')
        record=conn.execute('SELECT * FROM ra1_response_records WHERE project=%s AND run_id=%s AND attempt_id=%s',key).fetchone()
        require(record and record['state']=='candidate_ready' and record['error'] is None
            and record['digest']==link['record_digest'] and record['version']<link['attempt_version'],'E_INTEGRITY')
        assessment=conn.execute('SELECT * FROM rt_assessments WHERE project=%s AND run_id=%s AND assignment=%s',
            (row['project'],row['run_id'],row['assignment'])).fetchone()
        body=payload['body']
        require(assessment and assessment['assessor']==link['assessor']
            and assessment['fence']==body['fence'] and assessment['execution_digest']==body['execution_digest']
            and assessment['bundle_digest']==body['bundle_digest'] and assessment['assessment_digest']==body['assessment_digest']
            and self.store.blobs.get(assessment['bundle_ref'])==canonical(body['bundle'])
            and self.store.blobs.get(assessment['assessment_ref'])==canonical(body['assessment']),'E_INTEGRITY')
        return link,payload,record

    def phase_integrity(self,row):
        linked=self.store.conn.execute('SELECT 1 FROM ra1_acceptances WHERE project=%s AND run_id=%s AND attempt_id=%s',
            (row['project'],row['run_id'],row['id'])).fetchone()
        assessed=self.store.conn.execute('SELECT 1 FROM rt_assessments WHERE project=%s AND run_id=%s',
            (row['project'],row['run_id'])).fetchone()
        if row['state']=='accepted':require(linked and assessed,'E_INTEGRITY')
        else:require(not linked and not assessed,'E_INTEGRITY')

    def _retained(self,row,record):
        self.phase_integrity(row)
        if row['state']=='accepted':
            checked=self.link(row);require(checked and checked[2]['digest']==record['digest'],'E_INTEGRITY')
            # Verified accepted linkage ties this current phase to its immutable original candidate phase.
            original=dict(row,state=checked[2]['state'])
            payload=super()._retained(original,record)
            require(canonical(payload['packet'])==canonical(checked[1]['body']),'E_INTEGRITY')
            return payload
        return super()._retained(row,record)

    def history_authority(self,actor,row,deadlines):
        """Current private receipt read scope; no elapsed attempt/run/lease deadlines."""
        offer=self._sealed(row);scope=row['binding']['scope'];s=self.store
        require((actor['id'],actor['epoch'])==(scope['assessor'],scope['assessorEpoch']),'E_DENIED')
        actual={k:row[k] for k in ('project','run_id','assignment','gateway','gateway_epoch','policy_version')}
        expected={'project':scope['project'],'run_id':scope['run'],'assignment':offer['assignment'],
            'gateway':scope['gateway'],'gateway_epoch':scope['gatewayEpoch'],'policy_version':scope['raPolicyVersion']}
        require(canonical(actual)==canonical(expected),'E_INTEGRITY')
        g=s.conn.execute('''SELECT g.*,max(c.expires) AS expires FROM ra1_gateways g JOIN ra1_gateway_credentials c
            ON (g.id,g.epoch)=(c.gateway,c.epoch) WHERE g.id=%s AND g.enabled GROUP BY g.id''',(scope['gateway'],)).fetchone()
        config=s.conn.execute('''SELECT p.*,c.payload,i.enabled AS identity_enabled FROM rt_projects p JOIN rt_configs c
            ON (p.project,p.config_version)=(c.project,c.version) JOIN projects i ON i.id=p.project WHERE p.project=%s''',(row['project'],)).fetchone()
        policy=s.conn.execute('''SELECT p.* FROM ra1_policy_heads h JOIN ra1_policies p
            ON (h.project,h.version)=(p.project,p.version) WHERE h.project=%s''',(row['project'],)).fetchone()
        require(g and g['epoch']==scope['gatewayEpoch'] and row['project'] in g['projects']
            and config and config['identity_enabled'] and config['enabled'] and config['payload']['enabled']
            and config['payload']['outboundProviders']==[] and policy and policy['version']==row['policy_version']
            and policy['base_config']==config['config_version'] and policy['base_policy']==config['policy_version']
            and policy['payload']['enabled'] and digest(policy['payload'])==policy['digest'],'E_DENIED')
        deadlines.append(g['expires']);self.management._policy_scope(config,row['project'],policy['payload'])
        require(canonical(scope['capability']) in [canonical(v) for v in policy['payload']['ports']]
            and scope['derivationProfile']==policy['payload']['derivation_profile']
            and {v['artifactId'] for v in offer['sourceManifest'] if v['classification']=='safe'}<=set(policy['payload']['source_ids']),'E_DENIED')
        self._receipt_authority(g,policy,{'project':row['project'],'run_id':row['run_id'],'attempt_id':row['id']},deadlines)
        run=s.run(row['project'],row['run_id'])
        require((run['assignment'],run['fence'],run['effect_nonce'])==(offer['assignment'],offer['fence'],offer['effectNonce'])
            and (scope['grant'],scope['owner'],scope['ownerEpoch'],scope['worker'],scope['workerEpoch'])==
                (run['grant_id'],run['owner'],run['user_epoch'],run['worker'],run['worker_epoch']),'E_DENIED')
        evidence=s.conn.execute('SELECT * FROM rt_executions WHERE project=%s AND run_id=%s AND assignment=%s',
            (row['project'],row['run_id'],row['assignment'])).fetchone()
        require(evidence and evidence['work_accepted'] and self._execution_pin(evidence)==scope['executionPin']
                and evidence['record_digest']==row['binding']['collectorExecutionDigest']
                and sha(s.blobs.get(evidence['record_ref']))==evidence['record_digest'],'E_INTEGRITY')
        catalog,manifest,pin=self._catalog(run,s.snapshot(row['project'],run['snapshot']),row['binding']['fixtureId'])
        require(pin==row['binding']['catalogDigest'] and catalog['derivationDigest']==row['binding']['derivationDigest']
                and canonical(manifest)==canonical(offer['sourceManifest']),'E_INTEGRITY')
        self._clock(deadlines)

    def prior_acceptance(self,actor,row,p,deadlines):
        checked=self.link(row)
        if checked is None:
            orphan=self.store.conn.execute('SELECT 1 FROM rt_assessments WHERE project=%s AND run_id=%s',
                (row['project'],row['run_id'])).fetchone()
            require(not orphan and row['state']!='accepted','E_UNRESOLVED')
            return None
        link,payload,record=checked;self.history_authority(actor,row,deadlines)
        require(link['assessor']==actor['id'] and link['epoch']==actor['epoch'],'E_DENIED')
        request={'version':PUBLIC_VERSION,**p}
        require(digest(request)==link['request_digest'] and canonical(request)==canonical(payload['body']),'E_CONFLICT')
        self._retained(row,record)
        expected={'accepted':True,'assessmentDigest':payload['body']['assessment_digest']}
        require(canonical(expected)==canonical(payload['result']),'E_INTEGRITY')
        return expected

    def _read(self,credential,p,deadlines):
        result=super()._read(credential,p,deadlines)
        row=self.attempt(p);self.phase_integrity(row)
        if row['state']=='accepted':
            checked=self.link(row);require(checked,'E_INTEGRITY');self._retained(row,checked[2])
            result['assessmentAccepted']=True;result['candidateAvailable']=False
        return result


class GuardedApplication(Application):
    def __init__(self,schema,root,*,create=False,observer=None):
        self.observer=observer
        self.store=AcceptanceStore(schema,root,create=create)
        self.conn,self.identity,self.blobs=self.store.conn,self.store.identity,self.store.blobs
        self.authority=Acceptance(self.store)

    def _worker(self,op,token,p):
        if op=='worker_submit':
            with self.store.unit(token,kind='worker',project=p['project']):raise Error('E_UNRESOLVED')
        if op!='assessment_accept':return super()._worker(op,token,p)
        try:
            with self.store.unit(token,kind='assessor',project=p['project']) as (actor,deadlines):
                row=self.authority.attempt(p);prior=self.authority.prior_acceptance(actor,row,p,deadlines)
                if prior is not None:self.authority._last_read(deadlines);raise ReplayOnly(prior)
            self._notify('accept_read_plan')
            with self.store.unit(token,kind='assessor',project=p['project'],write=True) as (actor,deadlines):
                row=self.authority.attempt(p);prior=self.authority.prior_acceptance(actor,row,p,deadlines)
                if prior is not None:self.authority._last_read(deadlines);raise ReplayOnly(prior)
                params={'project':row['project'],'run_id':row['run_id'],'attempt_id':row['id']}
                frame,_=self.authority._assessor_packet(actor,params,deadlines)
                body=strict_json(frame)['result']  # Independent server-owned tree, never caller-owned nested objects.
                require(canonical({'version':PUBLIC_VERSION,**p})==canonical(body),'E_INTEGRITY')
                private_params={k:v for k,v in body.items() if k!='version'}
                run=self.store.run(row['project'],row['run_id']);snapshot=self.store.snapshot(row['project'],run['snapshot'])
                before=(run['version'],run['sequence'])
                result=Application._collect_or_assess(self,op,actor,private_params,run,snapshot)
                self._notify('assessment_rows_written')
                current=self.store.run(row['project'],row['run_id'])
                require(current['state']=='analyzing' and (current['version'],current['sequence'])==(before[0]+1,before[1]+1)
                    and canonical(result)==canonical({'accepted':True,'assessmentDigest':private_params['assessment_digest']}),'E_INTEGRITY')
                record=self.conn.execute('SELECT * FROM ra1_response_records WHERE project=%s AND run_id=%s AND attempt_id=%s',
                    (row['project'],row['run_id'],row['id'])).fetchone()
                version=self.conn.execute("UPDATE ra1_attempts SET state='accepted',version=version+1 WHERE project=%s AND run_id=%s AND id=%s RETURNING version",
                    (row['project'],row['run_id'],row['id'])).fetchone()['version']
                payload={'version':'ra1-acceptance-link-1.0.0','offerDigest':row['offer_digest'],'recordDigest':record['digest'],
                    'requestDigest':digest(body),'body':body,'result':result}
                ref=self.blobs.put(canonical(payload))
                self.conn.execute('INSERT INTO ra1_acceptances VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                    (row['project'],row['run_id'],row['id'],actor['id'],actor['epoch'],digest(body),record['digest'],Jsonb(ref),digest(payload),version))
                accepted=self.authority.attempt({'project':row['project'],'run_id':row['run_id']})
                self.authority.phase_integrity(accepted)
                self.authority._retained(accepted,record)  # Verify actual frozen rows + independent linkage before commit.
            return result
        except ReplayOnly as replay:return replay.result
        except (OSError,psycopg.Error):raise Error('E_DEPENDENCY') from None

    def _collect_or_assess(self,op,*args,**kwargs):
        require(op!='assessment_accept','E_DENIED')
        return super()._collect_or_assess(op,*args,**kwargs)

    def _publish(self,*args,**kwargs):raise Error('E_UNRESOLVED')

    def _read_locked(self,op,actor,p):
        result=super()._read_locked(op,actor,p)
        require(op not in ('report_read','source_read','report_export'),'E_VERSION')
        return result

    @contextmanager
    def release_unit(self,operation,token,body,result):
        with super().release_unit(operation,token,body,result):
            require(operation not in ('report_read','source_read','report_export'),'E_VERSION')
            yield
