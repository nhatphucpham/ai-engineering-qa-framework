"""Independent consumer of actual completed S9 endpoint bytes; no server serializer imports."""
import hashlib
import json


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


def consume(receiver,credential,expected=None):
    if not receiver.finished(credential):raise ValueError('Incomplete transport')
    data=receiver.received(credential)
    if not data.endswith(b'\n') or len(data)>65536:raise ValueError('Incomplete or unbounded frame')
    return validate(json.loads(data.decode('utf-8')),expected)
