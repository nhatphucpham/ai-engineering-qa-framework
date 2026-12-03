"""Independent TLS actor. Credentials enter stdin; stdout contains bounded metadata only."""
from pathlib import Path
import json,os,sys
root=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(root),str(root/'.cache/s2/deps'),str(root/'.cache/s6/deps')]
from runtime_candidate.transport import CandidateClient
from runtime_candidate.common import VERSION,Error,canonical,digest
from runtime_ra1.transport_client import RA1Client

def main():
    p=json.loads(sys.stdin.read());role=p.get('role')
    common={'role','token','port','certificate','project','run_id'}
    extra={'assessor':{'attempt_id'},'worker':{'attempt_id','assignment','fence','lease_token'},'user':{'artifact_id'}}
    if role not in extra or set(p)!=common|extra[role]:raise Error('E_INPUT')
    private=RA1Client('127.0.0.1',p['port'],p['certificate']);public=CandidateClient('127.0.0.1',p['port'],p['certificate'])
    scope={k:p[k] for k in ('project','run_id','attempt_id')} if role!='user' else {k:p[k] for k in ('project','run_id')}
    if role=='assessor':
        packet=private.authority('reasoning_candidate_read',p['token'],scope)['result']
        result=public.call('assessment_accept',p['token'],packet)
        out={'accepted':result['accepted'],'assessmentDigest':result['assessmentDigest'],'receivedPacketDigest':digest(packet)}
    elif role=='worker':
        assessment=private.authority('reasoning_worker_receipt',p['token'],scope)['result']['assessment_digest']
        body={k:p[k] for k in ('project','run_id','assignment','fence','lease_token')};body.update(version=VERSION,assessment_digest=assessment)
        result=public.call('worker_submit',p['token'],body)
        out={'state':result['state'],'reportId':result['reportId'],'assessmentDigest':assessment}
    elif role=='user':
        target={k:p[k] for k in ('project','run_id')};read=private.read('report_read',p['token'],target)['result']
        source=private.read('source_read',p['token'],dict(target,artifact_id=p['artifact_id']))['result']
        exported=private.read('report_export',p['token'],target)['result']
        assert read['provenance']==source['provenance']==exported['provenance']
        assert read['view']['humanDecision']=='pending' and read['view']['verification']=='failed' and read['view']['hasOpenMandatoryCoverage']
        out={'provenance':read['provenance'],'exportManifestSha256':exported['manifestSha256'],'sourceSha256':source['sha256'],
            'verification':read['view']['verification'],'hasOpenMandatoryCoverage':read['view']['hasOpenMandatoryCoverage']}
    else:raise Error('E_INPUT')
    return dict(ok=True,pid=os.getpid(),role=role,**out)

if __name__=='__main__':
    try:result=main()
    except Exception as exc:result={'ok':False,'pid':os.getpid(),'error':getattr(exc,'code',type(exc).__name__)}
    print(json.dumps(result,sort_keys=True));raise SystemExit(0 if result['ok'] else 2)
