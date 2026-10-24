from __future__ import annotations
import argparse, hashlib, json, sqlite3
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
p=argparse.ArgumentParser(); p.add_argument('--run-dir',required=True); p.add_argument('--expected-run-id',required=True); a=p.parse_args()
run=Path(a.run_dir).resolve(); run.relative_to((ROOT/'runs').resolve())
state=json.loads((run/'state.json').read_text(encoding='utf-8'))
snapshot_path=sorted((run/'state.json.snapshots').glob('snapshot-*.json'))[-1]
snapshot=json.loads(snapshot_path.read_text(encoding='utf-8'))
receipts=[json.loads(line) for line in (run/'controller-client-receipts.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
review=run/'results/native-agent-review.md'
checks={
 'run_id_bound':state.get('run_id')==a.expected_run_id==snapshot.get('run_id'),
 'snapshot_is_exact_authoritative_json':state==snapshot and snapshot_path.stem==f"snapshot-{state['revision']:012d}",
 'all_three_nodes_completed':len(state.get('tasks',[]))==3 and all(t['status']=='已完成' for t in state['tasks']),
 'native_agent_identity_recorded':any(t.get('agent_id')=='/root/v5_native_agent_review' and t.get('dispatch_id')=='a398524f-04a0-4dde-89f6-6f5714b33b03' for t in state['tasks']),
 'native_agent_result_reviewed_and_saved':review.is_file() and len(review.read_text(encoding='utf-8'))>200 and '安全边界与风险' in review.read_text(encoding='utf-8'),
 'completed_nodes_have_evidence':all(t.get('acceptance_result',{}).get('passed') is True and bool(t.get('acceptance_result',{}).get('results')) for t in state['tasks']),
 'idempotent_exact_replay_returned_original_revision':False,
}
cmdid='ead45780-71a3-4ee0-97ca-ff85b2c031fa'
replays=[r for r in receipts if r.get('command_id')==cmdid]
checks['idempotent_exact_replay_returned_original_revision']=len(replays)>=2 and replays[-1].get('revision_before')==replays[-1].get('revision_after')==state['revision'] and replays[-1].get('controller_receipt',{}).get('revision')==7
report={'run_id':state['run_id'],'revision':state['revision'],'plan_version':state['plan_version'],'snapshot_file':snapshot_path.name,'execution_log_events':len(state.get('execution_log',[])),'receipt_rows':len(receipts),'checks':checks,'passed':all(checks.values()),'agent_id':'/root/v5_native_agent_review','agent_dispatch_id':'a398524f-04a0-4dde-89f6-6f5714b33b03'}
out=ROOT/'evidence/v5.0.1-real-agent-e2e-final.json'; out.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(report,ensure_ascii=False,indent=2))
raise SystemExit(0 if report['passed'] else 1)
