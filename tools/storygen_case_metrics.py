#!/usr/bin/env python3
"""Read-only ledger metrics and byte-exact scheduling replay, never a new media review."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from harness import media, review_policy


def statistics(hashes, blobs):
    sizes={sha:(blobs/sha).stat().st_size for sha in set(hashes)}
    return {'attachment_occurrences':len(hashes),'unique_attachments':len(sizes),
            'attachment_bytes':sum(sizes[sha] for sha in hashes),'unique_attachment_bytes':sum(sizes.values()),
            'repeat_attachment_occurrences':len(hashes)-len(sizes)}


def analyze(ledger, blobs, jobs):
    ledger,blobs=Path(ledger).resolve(),Path(blobs).resolve()
    db=sqlite3.connect(ledger.as_uri()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
    marks=','.join('?' for _ in jobs)
    rows=[dict(r) for r in db.execute('SELECT a.*,r.metadata FROM asset_requests a LEFT JOIN asset_routes r ON a.id=r.request_id WHERE a.job IN ('+marks+') ORDER BY a.rowid',jobs)]
    events=[dict(r) for r in db.execute('SELECT * FROM events WHERE job IN ('+marks+') ORDER BY seq',jobs)]
    task_rows=[dict(r) for r in db.execute('SELECT id,created,state FROM jobs WHERE id IN ('+marks+')',jobs)]
    if len(task_rows)!=len(set(jobs)):raise ValueError('Every requested job must exist')
    for row in rows:row['body']=json.loads(row['request']);row['routing']=json.loads(row['metadata']) if row['metadata'] else {}
    per_kind=defaultdict(list);per_stage=defaultdict(list)
    for row in rows:
        body=row['body'];kind=body.get('validator',body['kind'])
        per_kind[kind].append(row);per_stage[kind+':'+row['routing'].get('stage','unknown')].append(row)
    def summarize(group):
        refs=[sha for row in group for sha in row['body'].get('references',[])]
        return {'requests':len(group),'targets':sum(len(r['body'].get('context',{}).get('expected',[])) for r in group),**statistics(refs,blobs)}
    requested={};received={}
    for event in events:
        data=json.loads(event['data'])
        if event['event']=='asset_requested':requested[data['request']]=event['created']
        elif event['event'] in {'asset_received','judgment_received'}:received[data['request']]=event['created']
    timing=[]
    for row in rows:
        start,end=requested.get(row['id']),received.get(row['id'])
        timing.append({'request_id':row['id'],'job':row['job'],'kind':row['body'].get('validator',row['body']['kind']),
            'stage':row['routing'].get('stage'),'issued':start,'received':end,
            'elapsed_seconds':end-start if start is not None and end is not None else None})
    phase_durations=[]
    terminal={'REVIEW_REQUIRED','RELEASED','FAILED','CANCELLED','BLOCKED'}
    for job in jobs:
        last=None;last_at=None
        for event in [e for e in events if e['job']==job]:
            if event['event']=='worker_stage':
                stage=json.loads(event['data'])
                if last is not None:phase_durations.append({'job':job,'stage':last,'wall_seconds':event['created']-last_at})
                last=stage;last_at=event['created']
            elif event['event'] in terminal and last is not None:
                phase_durations.append({'job':job,'stage':last,'wall_seconds':event['created']-last_at});last=None
    # Scheduling replay is deliberately separate from quality. Existing observations never approve new bytes/policy.
    groups=defaultdict(list);old_native=[];replayed=[]
    for row in rows:
        if not row['key'].startswith('visual-native'):continue
        body,route=row['body'],row['routing'];expected=body['context']['expected']
        if len(expected)!=1:raise ValueError('Replay input must be the legacy one-target request shape')
        ident=expected[0];scope=route['scope'];candidate=json.loads((blobs/scope).read_text())
        plan=json.loads((blobs/candidate['artifacts']['render_plan']).read_text())
        frame=media.observations(plan)[ident]
        shot=next(s['id'] for s in plan['shots'] if s['start']<=frame<s['end'])
        prompt=body['prompt'];decoder=json.JSONDecoder()
        bbox,_=decoder.raw_decode(prompt.split('Target bbox: ',1)[1])
        labels,_=decoder.raw_decode(prompt.split('labelled order: ',1)[1])
        refs=body['references'];has_crop=len(refs)==len(labels)+2
        if len(refs) not in {len(labels)+1,len(labels)+2}:raise ValueError('Unexpected native attachment mapping')
        if route['targets'][ident]['source_hash']!=refs[0]:raise ValueError('Native source hash mismatch')
        for sha in refs:
            with (blobs/sha).open('rb') as stream:
                if hashlib.file_digest(stream,'sha256').hexdigest()!=sha:raise ValueError('Attachment CAS hash mismatch')
        context=dict(zip(labels,[str(blobs/sha) for sha in refs[2 if has_crop else 1:]]))
        item={'id':ident,'shot':shot,'path':str(blobs/refs[0]),'crop':str(blobs/refs[1]) if has_crop else None,
              'bbox':bbox,'context':context,'original_request_id':row['id']}
        # Different task/candidate, schema or mandatory exclusions NEVER share a batch.
        policy=json.dumps({'schema':body['schema'],'exclude':route.get('exclude_clients',[])},sort_keys=True)
        groups[(row['job'],scope,policy)].append(item);old_native.append(row)
        receipt=json.loads((blobs/row['receipt']).read_text()) if row['receipt'] else None
        if receipt:
            observations=receipt['output']['observations']
            if [o['id'] for o in observations]!=expected:raise ValueError('Legacy receipt target mismatch')
            replayed.append({'request_id':row['id'],'receipt_sha256':row['receipt'],'candidate':scope,
                             'id':ident,'source_sha256':refs[0],'historical_observation':observations[0]})
    started=time.monotonic();batches=[]
    for (job,scope,_),items in groups.items():
        for batch in review_policy.native_batches(items):
            batches.append({'job':job,'candidate':scope,'targets':batch['targets'],'hashes':batch['hashes'],
                            'original_request_ids':[i['original_request_id'] for i in batch['items']]})
    pack_seconds=time.monotonic()-started
    old_ids=Counter((r['job'],r['routing']['scope'],i) for r in old_native for i in r['body']['context']['expected'])
    new_ids=Counter((b['job'],b['candidate'],t['id']) for b in batches for t in b['targets'])
    if old_ids!=new_ids:raise ValueError('Scheduling replay changed target coverage')
    old_summary=summarize(old_native)
    new_summary={'requests':len(batches),'targets':sum(len(b['targets']) for b in batches),
                 **statistics([sha for batch in batches for sha in batch['hashes']],blobs)}
    start=min(r['created'] for r in task_rows)
    end=max(e['created'] for e in events if e['event'] in terminal)
    result={'measurement':'frozen_read_only_ledger_plus_actual_attachment_bytes','jobs':jobs,
        'per_kind':{kind:summarize(group) for kind,group in per_kind.items()},
        'per_stage':{kind:summarize(group) for kind,group in per_stage.items()},'total':summarize(rows),
        'wall_time_seconds':end-start,'request_latency':timing,'worker_phase_intervals':phase_durations,
        'time_warning':'Request latency and worker-phase wall intervals include external work, waiting and manual orchestration; concurrent intervals must not be summed as compute time.',
        'event_counts':dict(Counter(e['event'] for e in events)),
        'model_invocations':None,'provider_tokens':None,'provider_cost':None,'actual_external_image_calls':None,
        'retry_warning':'A durable request or claim is not a provider invocation; historical provider retries and external image calls are not fully recorded.',
        'native_batch_replay':{'mode':'deterministic_scheduling_only_not_new_review','before':old_summary,'after':new_summary,
            'target_coverage_identical':True,'batches':batches,'historical_observations':replayed,
            'packing_seconds':pack_seconds,'new_model_calls':0,'new_quality_acceptance':False,
            'wall_time_or_cost_saving':None,
            'judgment_requests_counterfactual':sum(r['body']['kind']=='judgment' for r in rows)-len(old_native)+len(batches)}}
    db.close();return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ledger',required=True,type=Path);parser.add_argument('--blobs',required=True,type=Path)
    parser.add_argument('--job',action='append',required=True);parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args();result=analyze(args.ledger,args.blobs,args.job)
    with args.output.open('x') as stream:json.dump(result,stream,ensure_ascii=False,indent=2)
    print(json.dumps({'per_kind':result['per_kind'],'wall_time_seconds':result['wall_time_seconds'],
          'native_before':result['native_batch_replay']['before'],'native_after':result['native_batch_replay']['after'],
          'counterfactual_judgments':result['native_batch_replay']['judgment_requests_counterfactual']},ensure_ascii=False,indent=2))


if __name__=='__main__':main()
