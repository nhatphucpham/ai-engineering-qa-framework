"""Actual TLS release and independent actor processes; seeded setup, not full I/A."""
from contextlib import contextmanager
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from threading import Thread,Event,Lock,get_ident
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import http.client,json,os,socket,ssl,subprocess,sys,time,uuid
from runtime_candidate.application import Application
from runtime_candidate.common import VERSION as PUBLIC_VERSION,Error,canonical,digest,require,sha,strict_json
from runtime_candidate.storage import Jsonb,token_digest
from runtime_candidate.execution_projection import project
from runtime_candidate.transport import CandidateClient
from runtime_candidate.test_transport import make_test_certificate
from runtime_ra1.management import Management
from runtime_ra1.publication import PublicationAuthority
from runtime_ra1.read_delivery import ReadApplication
from runtime_ra1 import transport as tls
from runtime_ra1.transport_client import RA1Client,IncompleteResponse,authority_result
from spikes.p4d_ra1_s9.cases import Cases as Previous
from spikes.p4d_rc1.corpus import authored_response
from spikes.p4d_rc1.contracts import response_contract
from spikes.vf1.run_vf1 import build_job,OMITTED


class Cases(Previous):
    def unadmitted(self, port='openai', cls=PublicationAuthority):
        """Precompute/register a distinct scoped target before intake; no same-job fallback."""
        self.budget(); self.serial += 1
        base, s = self.base, self.base.s
        run_id = 'releaseRun' + str(self.serial)
        snapshot_id, fixture_id = 'releaseSnapshot' + str(self.serial), 'releaseFixture' + str(self.serial)
        record = deepcopy(base.f['record']); record['runId'] = run_id
        raw = canonical(record)
        job = build_job(record, sha(raw), [OMITTED], base.f['payloads'])
        target = dict(base.f['target'], runId=run_id, handoffId='releaseHandoff' + str(self.serial))
        projected = project(job, authored_response(job), target)
        sources = dict(base.f['sources'])
        sources['vf1-execution-record'] = (raw, 'restricted', base.f['sources']['vf1-execution-record'][2])
        sources['vf1-coverage-policy'] = (canonical(job), 'restricted', base.f['sources']['vf1-coverage-policy'][2])
        registered = Application.register_snapshot(base.facade, 'ra1Project', snapshot_id, 'repo_task', projected['bundle'],
                                                    sources=sources, mode='imported')
        intake = Application._command(base.facade, 'intake_snapshot', base.tokens['owner'],
            {'project': 'ra1Project', 'expected_config': 2, 'key': 'intake' + run_id, 'snapshot_ref': snapshot_id,
             'kind': 'repo_task', 'candidate_digest': registered['candidateDigest'], 'input_digest': registered['inputDigest']})
        Application._command(base.facade, 'run_start', base.tokens['owner'],
            {'project': 'ra1Project', 'run_id': run_id, 'expected_config': 2, 'grant': base.grant,
             'key': 'start' + run_id, 'intake_id': intake['intakeId']})
        assignment, effect = uuid.uuid4().hex, uuid.uuid4().hex
        lease=s.issue_token('l');self.forbidden.append(lease.encode())
        with s.unit(write=True):
            # Explicitly seeded assignment/accepted collector facts, not a full worker dispatcher.
            s.conn.execute('''UPDATE rt_runs SET state='awaiting_assessment',assignment=%s,fence=1,worker='workerA',worker_epoch=1,
                lease_hash=%s,lease_expires=clock_timestamp()+interval '10 minutes',
                run_deadline=clock_timestamp()+interval '10 minutes',effect_nonce=%s,effect_state='admitted'
                WHERE project='ra1Project' AND id=%s''', (assignment, token_digest(lease,'l'), effect, run_id))
            collector = {'mode': 'imported', 'inputDigest': registered['inputDigest'], 'fixtureId': fixture_id,
                         'jobDigest': digest(job), 'rawRecordSha256': sha(raw)}
            ref = s.blobs.put(canonical(collector))
            s.conn.execute('INSERT INTO rt_executions VALUES(%s,%s,%s,1,%s,%s,%s,%s,%s,true)',
                ('ra1Project', run_id, assignment, effect, Jsonb(ref), digest(collector),
                 Jsonb({'noExecutionRequired': True, 'mode': 'imported'}), 'collectorA'))
        safe_ids = sorted(a['id'] for a in job['artifacts'])
        manifest = [{'artifactId': aid, 'revision': revision, 'sha256': sha(data), 'bytes': len(data),
            'classification': 'safe' if aid in safe_ids else 'restricted', 'lineageIds': [] if aid in safe_ids else safe_ids}
            for aid, (data, _, revision) in sorted(sources.items())]
        proof = {'version': 'ra1-closed-authored-derivation-1.0.0', 'project': 'ra1Project', 'snapshot': snapshot_id,
            'target': target, 'sourceManifest': manifest, 'rawRecordSha256': sha(raw), 'jobDigest': digest(job),
            'responseContractDigest': digest(response_contract(job)), 'fieldOrigins': deepcopy(base.proof['fieldOrigins']),
            'derivationProfile': 'ra1-fixed-authored-outcome-1'}
        catalog = {'port': port, 'portDescriptor': base.ports[port], 'job': job, 'jobDigest': digest(job),
            'rawRecordSha256': sha(raw), 'expectedBundleDigest': registered['inputDigest'], 'assessor': 'assessorA',
            'reservation': [10, 20], 'derivationDigest': digest(proof)}
        gateway_id = 'releaseGateway' + str(self.serial)
        enrolled = Management(s).dispatch_authority(base.tokens['admin'], self.request('gateway_enroll',
            {'gateway_id': gateway_id, 'projects': ['ra1Project']}))
        require(enrolled['ok']); credential = enrolled['result']['credential']; self.forbidden.append(credential.encode())
        with s.unit(write=True):
            s.conn.execute('INSERT INTO ra1_fixture_catalog VALUES(%s,%s,%s,%s)', ('ra1Project', fixture_id, Jsonb(catalog), digest(catalog)))
            s.conn.execute('INSERT INTO ra1_derivation_registry VALUES(%s,%s,%s,%s)', ('ra1Project', fixture_id, Jsonb(proof), digest(proof)))
            s.conn.execute('INSERT INTO ra1_budget_accounts(project,run_id,policy_version,input_capacity,output_capacity) VALUES(%s,%s,2,30,40)',
                ('ra1Project', run_id))
        service = cls(s); receiver = None
        body = {'project': 'ra1Project', 'run_id': run_id, 'attempt_id': 'attempt' + run_id, 'fixture_id': fixture_id, 'key': 'admit' + run_id}
        admitted = None
        claim = {'project': 'ra1Project', 'run_id': run_id, 'attempt_id': body['attempt_id'],
                 'expected_attempt_version': 1, 'key': 'claim' + run_id}
        return SimpleNamespace(s=s, service=service, receiver=receiver, credential=credential, body=body,
            claim=claim, admitted=admitted, run=run_id, gateway_id=gateway_id,lease=lease)

    def fixture(self,phase='candidate',port='openai'):
        self.budget();self.namespaces+=1;require(self.namespaces<=18,'E_BUDGET')
        for handle in self.live:
            handle.close()
        start=len(self.handles);self.setup_base();self.submit_calls=0
        c=(self.unadmitted(port) if phase=='empty' else self.context(port) if phase=='admitted' else self.prepared(port)
            if phase=='candidate' else self.accepted(port) if phase=='accepted' else self.published(port))
        self.live=self.handles[start:];return c

    @contextmanager
    def server(self,c,observer=None):
        directory=self.workspace/('tls'+str(self.servers));self.servers+=1;directory.mkdir()
        cert,key=make_test_certificate(directory);app=ReadApplication(c.s.schema,c.s.root)
        try:server=tls.serve(app,cert,key,observer=observer)
        except BaseException:app.close();raise
        thread=Thread(target=server.serve_forever,kwargs={'poll_interval':0.02});thread.start()
        private=RA1Client('127.0.0.1',server.server_address[1],str(cert));public=CandidateClient('127.0.0.1',server.server_address[1],str(cert))
        try:yield server,private,public,cert,key
        finally:
            server.shutdown();server.server_close();thread.join(6);require(not thread.is_alive(),'E_UNRESOLVED')
            self.outcomes.extend(server.runtime.outcomes)

    def actor(self,server,cert,role,token,c):
        run=c.s.run('ra1Project',c.run)
        p={'role':role,'token':token,'port':server.server_address[1],'certificate':str(cert),'project':'ra1Project','run_id':c.run}
        if role=='worker':p.update(attempt_id=c.body['attempt_id'],assignment=run['assignment'],fence=run['fence'],lease_token=c.lease)
        elif role=='assessor':p['attempt_id']=c.body['attempt_id']
        else:p['artifact_id']=next(v['artifactId'] for v in self.offer(c)['sourceManifest'] if v['classification']=='safe')
        result=subprocess.run([sys.executable,'-B','-m','spikes.p4d_ra1_s10.actor'],input=canonical(p),capture_output=True,timeout=25,cwd=Path(__file__).resolve().parents[2])
        require(result.returncode==0 and not result.stderr,'E_UNRESOLVED');value=strict_json(result.stdout)
        require(value['ok'] and value['pid']!=os.getpid() and value['role']==role,'E_INTEGRITY');self.actor_pids.append(value['pid']);return value

    def scope(self,c):return {'project':'ra1Project','run_id':c.run,'attempt_id':c.body['attempt_id']}

    def raw(self,server,cert,target,token,body):
        context=ssl.create_default_context(cafile=str(cert))
        conn=http.client.HTTPSConnection('127.0.0.1',server.server_address[1],context=context,timeout=10)
        try:
            conn.request('POST',target,canonical(body),{'Content-Type':'application/json','Authorization':'Bearer '+token})
            reply=conn.getresponse();raw=reply.read(65537);return reply.status,strict_json(raw)
        finally:conn.close()

    def run(self):
        self.namespaces=0;self.servers=0;self.live=[];self.outcomes=[];self.actor_pids=[];self.read_calls=0;self.read_lock=Lock();self.user_count=0
        c=self.fixture('empty')
        root=Path(__file__).resolve().parents[2];probe=self.workspace/'source-probe';probe.mkdir()
        for name in tls.PINS:
            p=probe/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes((root/name).read_bytes())
        copied=probe/'runtime_ra1/transport_client.py';copied.write_bytes(copied.read_bytes()+b'\n')
        directory=self.workspace/'cold-cert';directory.mkdir();cert,key=make_test_certificate(directory)
        app=ReadApplication(c.s.schema,c.s.root)
        with patch.object(tls,'ROOT',probe):self.denial(lambda:tls.serve(app,cert,key),{'E_DEPENDENCY'})
        require(not hasattr(app,'_tls_owner'));app.close()
        self.mark('T01_cold_source_before_listener',copiedSourceDriftOnly=True,noOriginalSourceMutation=True)

        for port in ('local_host','openai','anthropic'):
            c=self.fixture('empty',port);before=self.counts(c);writes=[];original=tls._Request.write_tls
            def actual(handler,data):
                if handler.operation in ('reasoning_candidate_read','report_read','source_read','report_export'):
                    require(handler.server.runtime.app.store._unit_owner==get_ident(),'E_INTEGRITY')
                writes.append(len(data));return original(handler,data)
            with self.server(c) as (server,private,public,cert,key),patch.object(tls._Request,'write_tls',actual):
                admitted=private.authority('reasoning_admit',c.credential,c.body);claimed=private.authority('reasoning_release_claim',c.credential,c.claim)
                require(admitted['ok'] and claimed['ok']);require(server.runtime.operator_release(c.credential,self.scope(c))['ok'])
                obs=server.runtime.operator_response(self.base.tokens['admin'],c.credential,self.scope(c),self.event(c))
                result=private.authority('reasoning_record',c.credential,self.record_body(c,obs));require(result['result']['state']=='candidate_ready')
                assessed=self.actor(server,cert,'assessor',self.assessor,c);submitted=self.actor(server,cert,'worker',self.worker,c)
                viewed=self.actor(server,cert,'user',self.base.tokens['viewer'],c)
                require(assessed['accepted'] and submitted['state']=='completed' and assessed['assessmentDigest']==submitted['assessmentDigest']
                    and viewed['provenance']['fixtureId']==c.body['fixture_id'] and self.counts(c)[5:]==[1,1,1,1,1])
            require(writes and max(writes)<=4096 and len(set(self.actor_pids[-3:]))==3)
            self.mark('T02_actual_TLS_'+port,independentClientPids=self.actor_pids[-3:],serverPid=os.getpid(),actualPrivateGatewayLifecycle=True,
                actualNetworkCandidateThenPublicAcceptanceAndSubmit=True,maxPlaintextTLSSend=max(writes),seededAssignmentCollectorAndHeldLease=True)

        c=self.fixture('empty')
        with self.server(c) as (server,private,public,cert,key):
            bad=dict(c.body,fixture_id='missingFixture')
            for _ in range(3):
                self.denial(lambda:private.authority('reasoning_admit',c.credential,bad),{'E_INTEGRITY'})
                require(not server.runtime.channels and not server.runtime.app.authority._receivers)
            require(private.authority('reasoning_admit',c.credential,c.body)['ok'] and len(server.runtime.channels)==1)
        self.mark('T03_provisional_owner_rejection_cleanup',deniedRequestsCannotConsumePersistentChannelCapacity=True)

        c=self.fixture('admitted')
        with self.server(c) as (server,private,public,cert,key):
            require(private.authority('reasoning_admit',c.credential,c.body)['ok'] and not server.runtime.channels and not server.runtime.app.authority._receivers)
            self.denial(lambda:private.authority('reasoning_release_claim',c.credential,c.claim),{'E_DENIED'})
        self.mark('T04_cold_metadata_no_owner_adoption',freshRuntimeOverCommittedAttemptIsNotAProcessRestartProof=True)

        c=self.fixture('published')
        with self.server(c) as (server,private,public,cert,key):
            for operation in ('gateway_enroll','operator_release','operator_response','operator_usage'):
                status,result=self.raw(server,cert,'/ra1-authority/v1/'+operation,self.base.tokens['admin'],{'version':'ra1-authority-1.0.0','operation':operation,'params':{}})
                require(status==404 and result['ok'] is False and result['error']['code']=='E_ROUTE' and 'credential' not in canonical(result).decode())
            self.denial(lambda:public.call('report_read',self.base.tokens['viewer'],{'version':PUBLIC_VERSION,'project':'ra1Project','run_id':c.run}),{'E_VERSION'})
            self.denial(lambda:private.read('report_read',c.credential,{'project':'ra1Project','run_id':c.run}),{'E_AUTH'})
            status,result=self.raw(server,cert,'/ra1-read/v1/report_read',self.base.tokens['viewer'],{'version':'ra1-read-1.0.0','operation':'report_export','params':{'project':'ra1Project','run_id':c.run}})
            require(status==400 and result['error']['code']=='E_INPUT')
        self.mark('T05_fixed_routes_roles_and_private_controls',noNetworkGatewaySecretEnrollment=True,legacyAndRouteBodyMismatchDeny=True)

        for op,credential_kind,expected in (('reasoning_read','gateway','E_AUTH'),('reasoning_worker_receipt','worker','E_DENIED')):
            c=self.fixture('accepted');changed=[]
            def revoke_before_header(stage):
                if stage=='tls_pre_headers' and not changed:
                    changed.append(True);self.write(lambda conn:conn.execute('UPDATE ra1_gateways SET enabled=false WHERE id=%s',(c.gateway_id,)))
            with self.server(c,revoke_before_header) as (server,private,public,cert,key):
                credential=c.credential if credential_kind=='gateway' else self.worker
                self.denial(lambda:private.authority(op,credential,self.scope(c)),{expected})
                require(changed==[True])
        self.mark('T06_metadata_actual_release_scope',diagnosticAndWorkerDigestReauthorizedBeforeActualHeader=True)

        c=self.fixture('published');changed=[]
        config=c.s.conn.execute("SELECT payload FROM rt_configs WHERE project='ra1Project' AND version=2").fetchone()['payload'];narrow=deepcopy(config);narrow['sourceIds']=[]
        def revoke_body(stage):
            if stage=='tls_body_written:0' and not changed:
                changed.append(True);self.write(lambda conn:conn.execute("UPDATE rt_configs SET payload=%s WHERE project='ra1Project' AND version=2",(Jsonb(narrow),)))
        with self.server(c,revoke_body) as (server,private,public,cert,key):
            self.denial(lambda:private.read('report_export',self.base.tokens['viewer'],{'project':'ra1Project','run_id':c.run}),{'E_UNRESOLVED'})
            require(changed==[True])
        self.mark('T07_scope_after_body_incomplete',actualClientRequiresTerminatorNotJSONOrContentLength=True,sourceRevocationRetainedInIsolatedNamespace=True)

        c=self.fixture('published')
        def fail_marker(stage):
            if stage=='tls_eof_proven':raise OSError('synthetic loss before terminal marker')
        with self.server(c,fail_marker) as (server,private,public,cert,key):
            self.denial(lambda:private.read('report_read',self.base.tokens['viewer'],{'project':'ra1Project','run_id':c.run}),{'E_UNRESOLVED'})
        self.mark('T08_full_body_without_marker_rejected',successfulEOFProofDoesNotImplyPeerCompletion=True)

        c=self.fixture('candidate')
        packet=c.acceptBody
        for mode in ('missing','extra','digest','boolFence'):
            changed=deepcopy(packet)
            if mode=='missing':del changed['assessment']
            elif mode=='extra':changed['credential']='privateCanary'
            elif mode=='digest':changed['bundle_digest']='0'*64
            else:changed['fence']=True
            self.denial(lambda b=changed:authority_result('reasoning_candidate_read',b,self.scope(c)),{'E_INTEGRITY'})
        self.denial(lambda:authority_result('reasoning_worker_receipt',{'assessment_digest':'0'*64,'packet':packet},self.scope(c)),{'E_INTEGRITY'})
        self.denial(lambda:authority_result('reasoning_record',{'attempt_id':c.body['attempt_id'],'attempt_version':4,'state':'accepted'},self.scope(c)),{'E_INTEGRITY'})
        bad_bootstrap={'role':'user','token':self.base.tokens['viewer'],'port':0,'certificate':'not-read','project':'ra1Project','run_id':c.run,'artifact_id':'safeSource','lease_token':'l.roleCanary'}
        child=subprocess.run([sys.executable,'-B','-m','spikes.p4d_ra1_s10.actor'],input=canonical(bad_bootstrap),capture_output=True,timeout=10)
        require(child.returncode==2 and strict_json(child.stdout)['error']=='E_INPUT' and not child.stderr)
        self.mark('T09_closed_authority_consumer',malformedPacketSelfClaimsAndDigestOnlyExtrasDenied=True)

        c=self.fixture('published');directory=self.workspace/'lifecycle';directory.mkdir();cert,key=make_test_certificate(directory)
        app=ReadApplication(c.s.schema,c.s.root)
        self.denial(lambda:tls.serve(app,directory/'missing.pem',key),{'E_DEPENDENCY'})
        require(not hasattr(app,'_tls_owner'))
        occupied=socket.socket();occupied.bind(('127.0.0.1',0));occupied.listen()
        try:self.denial(lambda:tls.serve(app,cert,key,port=occupied.getsockname()[1]),{'E_DEPENDENCY'})
        finally:occupied.close()
        require(not hasattr(app,'_tls_owner'))
        self.servers+=1;server=tls.serve(app,cert,key);thread=Thread(target=server.serve_forever,kwargs={'poll_interval':0.02});thread.start()
        self.denial(lambda:tls.serve(app,cert,key),{'E_CONFLICT'})
        peer=ssl.create_default_context(cafile=str(cert)).wrap_socket(socket.create_connection(('127.0.0.1',server.server_address[1]),timeout=3),server_hostname='127.0.0.1')
        peer.sendall(('POST /ra1-read/v1/report_read HTTP/1.1\r\nHost: '+server.authority+'\r\nContent-Length: 100\r\n').encode())
        start=time.monotonic();closed=[];close=app.close
        def once():closed.append(True);return close()
        with patch.object(app,'close',once):
            server.shutdown();server.server_close();server.server_close()
        peer.close();thread.join(6)
        require(time.monotonic()-start<6 and closed==[True] and not thread.is_alive() and not server.active and not server.handlers)
        self.mark('T10_bounded_incomplete_request_shutdown',failedStartRetryNoWrapperStack=True,duplicateLiveServeDenied=True,sharedAppClosedExactlyOnce=True,seconds=time.monotonic()-start)

        timing=[]
        for mode in ('expiry','partial_marker'):
            c=self.fixture('published');token=self.base.tokens['viewer'];last=[];sent=bytearray();received=bytearray();complete_markers=[];expiry_witness=[];terminal_prefix=[]
            request={'version':'ra1-read-1.0.0','operation':'report_export','params':{'project':'ra1Project','run_id':c.run}}
            expected=canonical(c.app._buffer(token,request))+b'\n'
            if mode=='expiry':self.write(lambda conn:conn.execute("UPDATE access_tokens SET expires=clock_timestamp()+interval '8 seconds' WHERE digest=%s",(token_digest(token,'a'),)))
            before=self.counts(c);original=tls._Request.write_tls;original_chunks=RA1Client._chunks
            class Monitor:
                def __init__(self,fp):self.fp=fp;self.next_payload=None
                def __getattr__(self,name):return getattr(self.fp,name)
                def readline(self,n):
                    line=self.fp.readline(n)
                    if line and not line.endswith(b'\r\n'):terminal_prefix.append(line)
                    if line.endswith(b'\r\n'):
                        try:self.next_payload=int(line[:-2],16)
                        except ValueError:self.next_payload=None
                    return line
                def read(self,n):
                    value=self.fp.read(n)
                    if self.next_payload is not None:
                        if self.next_payload>0:received.extend(value)
                        elif value==b'\r\n':complete_markers.append(True)
                        self.next_payload=None
                    return value
            def observed_chunks(response):
                fp=response.fp;response.fp=Monitor(fp)
                try:return original_chunks(response)
                finally:response.fp=fp
            def faulty(handler,data):
                if data.startswith(b'HTTP/'):return original(handler,data)
                if data==b'0\r\n\r\n':
                    if mode=='partial_marker':last.append(True);original(handler,b'0\r');raise OSError('synthetic partial terminal marker')
                    return original(handler,data)
                prefix,tail=data.split(b'\r\n',1);size=int(prefix,16)
                require(size>0 and len(tail)==size+2 and tail.endswith(b'\r\n'))
                original(handler,data);sent.extend(tail[:-2])
                if mode=='expiry' and len(sent)==len(expected):
                    require(bytes(sent)==expected);last.append(True)
                    handler.server.runtime.app.conn.execute("SELECT pg_sleep(GREATEST(EXTRACT(EPOCH FROM expires-clock_timestamp()),0)::double precision+0.1) FROM access_tokens WHERE digest=%s",(token_digest(token,'a'),))
                    observed=handler.server.runtime.app.conn.execute('SELECT expires,clock_timestamp() AS observed FROM access_tokens WHERE digest=%s',(token_digest(token,'a'),)).fetchone()
                    require(observed['observed']>=observed['expires'])
                    expiry_witness.append({'expired':True,'expiresAt':observed['expires'].isoformat(),'observedAt':observed['observed'].isoformat()})
            with self.server(c) as (server,private,public,cert,key),patch.object(tls._Request,'write_tls',faulty),patch.object(RA1Client,'_chunks',staticmethod(observed_chunks)):
                self.denial(lambda:private.read('report_export',token,request['params']),{'E_UNRESOLVED'})
            require(last==[True] and bytes(sent)==bytes(received)==expected and not complete_markers and self.counts(c)==before)
            require((len(expiry_witness)==1 and expiry_witness[0]['expired'] is True and not terminal_prefix) if mode=='expiry' else terminal_prefix==[b'0\r'])
            timing.append({'expiryWitness':expiry_witness,'terminalPrefixHex':[v.hex() for v in terminal_prefix],'mode':mode,'expectedSha256':sha(expected),'receivedSha256':sha(bytes(received)),'receivedBytes':len(received),'completeTerminalMarkers':0})
        self.mark('T13_final_TLS_body_expiry_and_partial_marker',actualAfterSendClockFailurePreventsCompletion=True,partialTerminatorRejectedByIndependentClient=True,noSecondJSONOrBusinessMutation=True,actualClientBodyProof=timing)

        c=self.fixture('empty');before=self.nonce(c)
        with self.server(c) as (server,private,public,cert,key):
            with ThreadPoolExecutor(max_workers=2) as pool:results=[f.result(30) for f in (pool.submit(private.authority,'reasoning_admit',c.credential,c.body),pool.submit(private.authority,'reasoning_admit',c.credential,c.body))]
            require(results[0]==results[1] and results[0]['ok'] and len(server.runtime.channels)==1 and len(server.runtime.app.authority._receivers)==1)
            require(self.one_witness(c,before) and c.s.conn.execute('SELECT count(*) AS n FROM ra1_attempts WHERE run_id=%s',(c.run,)).fetchone()['n']==1)
        self.mark('T12_concurrent_original_owner',oneAdmissionReservationOwnerAndWitness=True,sameKeyReplayExact=True)

        c=self.fixture('empty')
        with self.server(c) as (server,private,public,cert,key):
            save=server.runtime.app.store._save_witness
            def uncertain(value):save(value);raise OSError('synthetic postwitness admission loss')
            with patch.object(server.runtime.app.store,'_save_witness',uncertain):self.denial(lambda:private.authority('reasoning_admit',c.credential,c.body),{'E_DEPENDENCY'})
            require(len(server.runtime.channels)==1 and len(server.runtime.app.authority._receivers)==1)
            self.denial(lambda:private.authority('reasoning_admit',c.credential,c.body),{'E_UNRESOLVED'})
            require(c.s.conn.execute('SELECT count(*) AS n FROM ra1_attempts WHERE run_id=%s',(c.run,)).fetchone()['n']==0)
        self.mark('T11_uncertain_original_owner_retained',noProvisionalCleanupOnUnprovedWitnessRollback=True,noRepairOrRetrySend=True)
        return dict(scope='S10 reference_TLS_only; full I-A OPEN',independentActorPids=self.actor_pids,serverPid=os.getpid(),
            namespaces=self.namespaces,servers=self.servers,actualHTTPTransportTested=True,actualServerProcessRestartTested=False,
            ordinaryWorkerDispatches=0,qaModelInvocations=0,fullRA1CasesNotRun=27,seededAssignmentAndCollectorFacts=True,
            seededOriginalHeldLease=True,partialFrameAccountingSupported=False,localDeliveryOutcomes=self.outcomes)
