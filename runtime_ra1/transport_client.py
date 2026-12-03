"""Independent verified RA1 TLS client; complete chunk terminator required, no retries."""
from contextlib import closing
import hashlib
import http.client
import json
import re
import ssl
from runtime_candidate.common import Error,canonical,require,strict_json
from runtime_candidate.transport import _address,BEARER,STATUS,JSON_TYPE

READ_VERSION='ra1-read-1.0.0'
AUTH_VERSION='ra1-authority-1.0.0'
READ_OPS=frozenset(('report_read','source_read','report_export'))
AUTH_OPS=frozenset(('gateway_revoke','policy_set','reasoning_admit','reasoning_release_claim',
    'reasoning_record','reasoning_account','reasoning_candidate_read','reasoning_worker_receipt','reasoning_read'))


class IncompleteResponse(Error):
    def __init__(self):super().__init__('E_UNRESOLVED')


def raw(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode('utf-8')
def pin(value):return hashlib.sha256(raw(value)).hexdigest()
def exact(value,keys):
    if type(value) is not dict or set(value)!=set(keys.split()):raise ValueError('Closed shape mismatch')

def provenance(value):
    exact(value,'evidenceMode observationOrigin reasoningOrigin executionObserved humanDecision fixtureId')
    if value['executionObserved'] is not False or value!={'evidenceMode':'imported','observationOrigin':'authored_fixture','reasoningOrigin':'authored_fixture',
        'executionObserved':False,'humanDecision':'pending','fixtureId':value['fixtureId']} or type(value['fixtureId']) is not str:raise ValueError('Not imported authored evidence')

def validate(envelope,expected=None):
    exact(envelope,'version operation result')
    if envelope['version']!='ra1-read-1.0.0':raise ValueError('Read version downgrade')
    op=envelope['operation'];result=envelope['result'];provenance(result['provenance'])
    if expected is not None and op!=expected['operation']:raise ValueError('Operation mismatch')
    if op=='source_read':
        exact(result,'sourceVersion artifactId revision sha256 byteLength text sourceBytesOrigin provenance')
        content=result['text'].encode('utf-8')
        if result['sourceVersion']!='ra1-source-1.0.0' or result['sourceBytesOrigin']!='registered_synthetic_source' or hashlib.sha256(content).hexdigest()!=result['sha256'] or len(content)!=result['byteLength']:raise ValueError('Source descriptor mismatch')
        if expected is not None and result['artifactId']!=expected['params']['artifact_id']:raise ValueError('Source target mismatch')
        return envelope
    view=result['view'];provenance(view['provenance'])
    if expected is not None and view['runId']!=expected['params']['run_id']:raise ValueError('Run target mismatch')
    if view['viewVersion']!='ra1-view-1.0.0' or view['provenance']!=result['provenance']:raise ValueError('Detached provenance mismatch')
    if any(s['provenanceKind']!='imported' or s['observationOrigin']!='authored_fixture' for s in view['sources']):raise ValueError('Execution label downgrade')
    if pin(result['sourceLinks'])!=result['sourceLinksSha256']:raise ValueError('Links descriptor mismatch')
    if op=='report_read':
        exact(result,'reportId view viewSha256 viewByteLength sourceLinks sourceLinksSha256 provenance')
        if result['reportId']!=view['reportId']:raise ValueError('Report target mismatch')
        if pin(view)!=result['viewSha256'] or len(raw(view))!=result['viewByteLength']:raise ValueError('Delivery view descriptor mismatch')
    elif op=='report_export':
        exact(result,'view sourceLinks sourceLinksSha256 provenance manifest manifestSha256')
        manifest=result['manifest'];exact(manifest,'version project runId reportId configVersion policyVersion entries classification')
        if manifest['version']!='ra1-export-1.0.0' or manifest['classification']!='target_scoped_derived_view' or pin(manifest)!=result['manifestSha256']:raise ValueError('Export manifest mismatch')
        if (manifest['runId'],manifest['reportId'])!=(view['runId'],view['reportId']):raise ValueError('Detached target mismatch')
        if expected is not None and manifest['project']!=expected['params']['project']:raise ValueError('Project target mismatch')
        payloads={'report_view':view,'source_links':result['sourceLinks'],'provenance':result['provenance']}
        if len(manifest['entries'])!=3 or {e['kind'] for e in manifest['entries']}!=set(payloads):raise ValueError('Export entries mismatch')
        for entry in manifest['entries']:
            exact(entry,'kind sha256 byteLength');value=payloads[entry['kind']]
            if pin(value)!=entry['sha256'] or len(raw(value))!=entry['byteLength']:raise ValueError('Detached descriptor mismatch')
    else:raise ValueError('Unknown operation')
    return envelope


PHASES=frozenset(('admitted','release_claimed','candidate_ready','accounting_unresolved','refused','incomplete',
    'malformed','unsupported','provider_error','unresolved_send','accepted','published'))

def positive(value):return type(value) is int and value>0
def hexpin(value):return type(value) is str and re.fullmatch('[a-f0-9]{64}',value) is not None
def ident(value):return type(value) is str and re.fullmatch('[A-Za-z][A-Za-z0-9._-]{0,95}',value) is not None

def authority_result(operation,result,params):
    try:
        if operation=='reasoning_candidate_read':
            exact(result,'version project run_id assignment fence effect_nonce bundle assessment bundle_digest assessment_digest execution_digest')
            require(result['version']=='m50-application-1.1.0' and result['project']==params['project'] and result['run_id']==params['run_id']
                and positive(result['fence']) and all(type(result[k]) is str and re.fullmatch('[a-f0-9]{32}',result[k]) for k in ('assignment','effect_nonce'))
                and type(result['bundle']) is dict and type(result['assessment']) is dict
                and all(hexpin(result[k]) for k in ('bundle_digest','assessment_digest','execution_digest'))
                and pin(result['bundle'])==result['bundle_digest'] and pin(result['assessment'])==result['assessment_digest'],'E_INTEGRITY')
            from pathlib import Path
            from jsonschema import Draft202012Validator
            root=Path(__file__).resolve().parents[1]
            for name,value in (('qa-contract-v2.schema.json',result['bundle']),('qa-assessment-v2.schema.json',result['assessment'])):
                schema=json.loads((root/'schemas'/name).read_text(encoding='utf-8'))
                require(Draft202012Validator(schema).is_valid(value),'E_INTEGRITY')
            runs=result['bundle']['runs']
            require(len(runs)==1 and runs[0]['id']==params['run_id'] and runs[0]['projectId']==params['project']
                and result['assessment']['projectId']==params['project'] and result['assessment']['handoffId']==runs[0]['handoffId'],'E_INTEGRITY')
        elif operation=='reasoning_worker_receipt':
            exact(result,'assessment_digest');require(hexpin(result['assessment_digest']),'E_INTEGRITY')
        elif operation=='gateway_revoke':
            exact(result,'gateway_id epoch enabled');require(result['gateway_id']==params['gateway_id']
                and positive(result['epoch']) and result['epoch']==params['expected_epoch']+1 and result['enabled'] is False,'E_INTEGRITY')
        elif operation=='policy_set':
            exact(result,'project ra_policy_version');require(result['project']==params['project'] and positive(result['ra_policy_version'])
                and result['ra_policy_version']==params['expected_ra_policy']+1,'E_INTEGRITY')
        elif operation=='reasoning_release_claim':
            exact(result,'release_id attempt_version state');require(type(result['release_id']) is str and re.fullmatch('[a-f0-9]{32}',result['release_id'])
                and type(result['attempt_version']) is int and result['attempt_version']==2 and result['state']=='release_claimed','E_INTEGRITY')
        else:
            wanted={'reasoning_admit':'attempt_id attempt_version state offerDigest',
                'reasoning_record':'attempt_id attempt_version state','reasoning_account':'attempt_id attempt_version accounting_status',
                'reasoning_read':'attempt_id attempt_version state intentOpen accountingStatus fences candidateAvailable assessmentAccepted reportAvailable'}
            require(operation in wanted,'E_INTEGRITY');exact(result,wanted[operation])
            require(result['attempt_id']==params['attempt_id'] and positive(result['attempt_version']),'E_INTEGRITY')
            if operation=='reasoning_account':require(result['accounting_status'] in ('pending','reconciled','incident'),'E_INTEGRITY')
            else:
                allowed=PHASES-{'admitted','release_claimed','accepted','published'} if operation=='reasoning_record' else PHASES
                require(result['state'] in allowed,'E_INTEGRITY')
            if operation=='reasoning_admit':require(type(result['attempt_version']) is int and result['attempt_version']==1
                and result['state']=='admitted' and hexpin(result['offerDigest']),'E_INTEGRITY')
            if operation=='reasoning_read':
                exact(result['fences'],'cancelled expired authorityCurrent')
                require(all(type(v) is bool for v in result['fences'].values())
                    and all(type(result[k]) is bool for k in ('intentOpen','candidateAvailable','assessmentAccepted','reportAvailable'))
                    and result['accountingStatus'] in ('pending','reconciled','incident'),'E_INTEGRITY')
        return result
    except (ValueError,KeyError,TypeError):raise Error('E_INTEGRITY') from None


class RA1Client:
    def __init__(self,host,port,certificate_path,*,timeout=15):
        self.host=str(_address(host));self.port=port;self.timeout=timeout
        self.tls=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT);self.tls.minimum_version=ssl.TLSVersion.TLSv1_2
        self.tls.load_verify_locations(cafile=certificate_path)

    @staticmethod
    def _chunks(response):
        result=bytearray();metadata=0;chunks=0
        try:
            while True:
                line=response.fp.readline(17);metadata+=len(line)
                if not line.endswith(b'\r\n'):raise IncompleteResponse()
                require(re.fullmatch(rb'(?:0|[1-9a-f][0-9a-f]{0,2})\r\n',line) and metadata<=1024,'E_INTEGRITY')
                count=int(line[:-2],16)
                if count==0:
                    final=response.fp.read(2)
                    if len(final)!=2:raise IncompleteResponse()
                    require(final==b'\r\n','E_INTEGRITY')
                    return bytes(result)
                chunks+=1;require(count<=4088 and chunks<=32 and len(result)+count<=65536,'E_BUDGET')
                part=response.fp.read(count);tail=response.fp.read(2);metadata+=2
                if len(part)!=count or tail!=b'\r\n':raise IncompleteResponse()
                result.extend(part)
        except (OSError,EOFError,http.client.HTTPException):raise IncompleteResponse() from None

    def _request(self,profile,operation,token,request):
        require(type(token) is str and BEARER.fullmatch('Bearer '+token),'E_AUTH')
        body=canonical(request);require(len(body)<=65536,'E_BUDGET')
        authority_host='['+self.host+']' if ':' in self.host else self.host
        headers={'Host':authority_host+':'+str(self.port),'Authorization':'Bearer '+token,'Content-Type':JSON_TYPE}
        conn=http.client.HTTPSConnection(self.host,self.port,context=self.tls,timeout=self.timeout)
        try:
            with closing(conn):
                conn.request('POST','/ra1-'+profile+'/v1/'+operation,body,headers)
                response=conn.getresponse();pairs=response.getheaders();names=[k.lower() for k,v in pairs]
                require(len(names)==len(set(names)) and len(names)<=64 and sum(len(k)+len(v)+4 for k,v in pairs)<=32768,'E_INTEGRITY')
                require('content-length' not in names and response.getheader('Transfer-Encoding')=='chunked'
                    and response.getheader('Content-Type')==JSON_TYPE and response.getheader('Connection')=='close'
                    and response.getheader('Cache-Control')=='no-store' and response.getheader('X-Content-Type-Options')=='nosniff','E_INTEGRITY')
                encoded=self._chunks(response);envelope=strict_json(encoded,65536)
                version=READ_VERSION if profile=='read' else AUTH_VERSION
                require(type(envelope) is dict and envelope.get('version')==version and envelope.get('operation')==operation,'E_INTEGRITY')
                if response.status!=200:
                    require(set(envelope)=={'version','operation','ok','error'} and envelope['ok'] is False
                        and type(envelope['error']) is dict and set(envelope['error'])=={'code'},'E_INTEGRITY')
                    code=envelope['error']['code'];require(type(code) is str and STATUS.get(code)==response.status,'E_INTEGRITY');raise Error(code)
                if profile=='read':
                    try:return validate(envelope,request)
                    except (ValueError,KeyError,TypeError):raise Error('E_INTEGRITY') from None
                require(set(envelope)=={'version','operation','ok','result'} and envelope['ok'] is True and type(envelope['result']) is dict,'E_INTEGRITY')
                authority_result(operation,envelope['result'],request['params'])
                return envelope
        except (OSError,EOFError,http.client.HTTPException):raise IncompleteResponse() from None

    def read(self,operation,token,params):
        require(operation in READ_OPS,'E_INPUT')
        return self._request('read',operation,token,{'version':READ_VERSION,'operation':operation,'params':params})

    def authority(self,operation,token,params):
        require(operation in AUTH_OPS,'E_INPUT')
        return self._request('authority',operation,token,{'version':AUTH_VERSION,'operation':operation,'params':params})
