"""Versioned delivery metadata and human review navigation, never new media verdicts."""
import html
import json
from pathlib import Path
from harness import creative, media, review_policy
from harness.store import canonical, digest


def lineage(store, candidate):
    chain, seen = [], set()
    while candidate:
        if candidate in seen: raise ValueError('Cyclic candidate lineage')
        seen.add(candidate)
        item = store.read_json(candidate)
        with store.connection() as db:
            row = db.execute('SELECT j.id,j.spec,j.controller,j.created FROM candidates c JOIN jobs j ON c.job=j.id WHERE c.hash=?',
                             (candidate,)).fetchone()
        if row is None: raise ValueError('Candidate has no owning task')
        spec = json.loads(row['spec'])
        revision = store.read_json(spec['revision']) if spec.get('revision') else {}
        chain.append({'candidate': candidate, 'job': row['id'], 'controller': row['controller'] or 'local',
                      'task_created': row['created'], 'artifacts': item['artifacts'], 'spec': spec,
                      'revision': revision})
        candidate = revision.get('parent')
    return chain


def describe(store, candidate, plan, reports):
    chain = lineage(store, candidate)
    creators = sorted({item['controller'] for item in chain})
    submitters = sorted({o['provenance']['client_id'] for report in reports.values()
                         for o in report.get('observations', []) if o.get('provenance')})
    roles = {client: store.client_role(client) or 'legacy_controller' for client in submitters}
    submission_records = [store.read_json(o['provenance']['receipt_hash']).get('submission')
                          for report in reports.values() for o in report.get('observations', []) if o.get('provenance')]
    generations = []
    with store.connection() as db:
        columns = {r['name'] for r in db.execute('PRAGMA table_info(asset_requests)')}
        owner_column = 'dispatch_client' if 'dispatch_client' in columns else 'NULL AS dispatch_client'
        for item in reversed(chain):
            for row in db.execute('SELECT id,request,receipt,'+owner_column+' FROM asset_requests WHERE job=? ORDER BY rowid', (item['job'],)):
                request = json.loads(row['request'])
                if request['kind'] != 'image' or not row['receipt']: continue
                receipt = store.read_json(row['receipt'])
                generations.append({'request_id': row['id'], 'receipt_sha256': row['receipt'],
                    'image_sha256': receipt.get('image_hash', receipt.get('output', {}).get('image_hash')),
                    'prompt': request['prompt'], 'references': request.get('references', []),
                    'submitted_by': row['dispatch_client'] or 'local'})
    shot_versions = []
    for shot in plan['shots']:
        history = []
        for item in reversed(chain):
            for change in item['revision'].get('changes', []):
                if change.get('kind') == 'replace_image' and change.get('shot') == shot['id']:
                    history.append({'candidate': item['candidate'], **change})
        latest = history[-1] if history else None
        current_sha = digest(shot['path']) if Path(shot['path']).is_file() else Path(shot['path']).name
        latest_sha = (latest.get('image_sha256') or Path(latest.get('path', '')).name) if latest else None
        description = (latest.get('current_description') if latest and latest_sha == current_sha
                       else (shot.get('expectation') if not latest else None))
        notes = []
        for o in reports.get('visual', {}).get('observations', []):
            if o['id'].startswith(shot['id']+':') and o.get('defect') and o['defect'] not in notes:
                notes.append(o['defect'])
        shot_versions.append({'shot': shot['id'], 'image_sha256': Path(shot['path']).name if not Path(shot['path']).is_file() else digest(shot['path']),
            'current_description': description,
            'description_basis': 'revision_intent' if description and latest else ('frozen_plan_intent' if not latest else 'missing_revision_description'),
            'recorded_visual_observations': notes, 'changes': history})
    packet = next((store.read_json(i['spec']['creative']) for i in chain if i['spec'].get('creative')), None)
    timing = None
    with store.connection() as db:
        for item in chain:
            row = db.execute("SELECT result FROM stages WHERE job=? AND name='creative-timing' ORDER BY created DESC LIMIT 1", (item['job'],)).fetchone()
            if row:
                timing = store.read_json(json.loads(row['result'])['artifacts']['report']); break
    with store.connection() as db:
        finished = [r[0] for item in chain for r in db.execute(
            "SELECT created FROM events WHERE job=? AND event IN ('REVIEW_REQUIRED','RELEASED')", (item['job'],))]
    production_time = {'wall_seconds': max(finished)-min(i['task_created'] for i in chain) if finished else None,
                       'basis': 'ledger_admission_to_recorded_terminal_includes_waiting_and_external_work',
                       'revision_tasks': len(chain)-1, 'human_revision_count': chain[0]['spec'].get('experiment', {}).get('human_revision_count')}
    return {'format_version': 2, 'production_time': production_time, 'entrypoint': 'START_HERE.html', 'candidate_lineage': chain,
            'shot_versions': shot_versions, 'image_generation_records': generations,
            'creative_preflight': packet or {'status': 'not_recorded_for_legacy_production'},
            'creative_timing': timing or {'status': 'not_recorded'},
            'experiment': chain[0]['spec'].get('experiment', creative.experiment_metadata()),
            'source_assurance': {'content_controller_credentials': creators,
                'image_submission_credentials': sorted({g['submitted_by'] for g in generations}),
                'observation_submission_credentials': submitters, 'registered_roles': roles,
                'separate_review_credentials_used': bool(submission_records) and all(
                    r and r.get('registered_role') == 'review' and r['submitted_by'] not in creators for r in submission_records),
                'submission_attestation': 'service_recorded_at_receipt' if submission_records and all(submission_records) else 'legacy_receipts_not_attested',
                'observer_execution_identity': 'not_attested', 'independent_reasoning_verified': False,
                'boundary': 'The ledger authenticates submitters and enforces routing; it does not attest which model/person executed reasoning.'}}


def human_review(plan, summary, reports):
    ranges, offset = [], 0
    for caption in plan['captions']:
        end = offset + len(media.normalize(caption['text']))
        ranges.append((offset, end, caption)); offset = end
    cues = []
    for index, edit in enumerate(reports.get('asr', {}).get('edits', [])):
        span = edit.get('source_span')
        valid = isinstance(span, list) and len(span) == 2 and all(type(x) is int for x in span) and 0 <= span[0] <= span[1] <= offset
        a, b = span if valid else (0, 0)
        matched = [c for left, right, c in ranges if left < max(b, a+1) and right > a] if valid else []
        cues.append({'id': 'asr-'+str(index), **edit,
            'start_seconds': max(0, matched[0]['start']/plan['fps']-.5) if matched else None,
            'end_seconds': min(plan['frames']/plan['fps'], matched[-1]['end']/plan['fps']+.5) if matched else None,
            'localization': 'actual_caption_window_not_word_exact' if matched else 'unlocalized',
            'listened': False, 'decision': None, 'note': ''})
    return {'candidate': summary['candidate'], 'video_sha256': summary.get('video_sha256'),
            'reviewer': None, 'reviewed_at': None, 'cues': cues,
            'listening_status': reports.get('listening', {}).get('status', 'not_run'),
            'scope': 'human_review_record_only; does_not_change_acceptance_or_release'}


def storyboard(plan, summary):
    # Reuse established verdict/scope/notes formatting, but never reuse a replaced image's stale expectation.
    import copy
    from harness import delivery
    current = copy.deepcopy(plan)
    versions = summary.get('delivery_details', {}).get('shot_versions', [])
    by_id = {s['shot']: s for s in versions}
    for shot in current['shots']:
        item = by_id.get(shot['id'], {})
        if item.get('changes'):
            shot['expectation'] = item.get('current_description') or (
                '图片已替换，旧生成要求已归入历史；本次未记录新构图说明。已有绑定观察：' +
                '；'.join(item.get('recorded_visual_observations', [])[:2]))
    text = delivery.storyboard(current, summary).replace('画面应当成立的状态', '当前构图意图 / 已有观察')
    text += '\n## 当前图片与修订链\n\n候选：`'+summary['candidate']+'`。完整原计划、提示词与修订记录见 lineage.json；不回写历史证据。\n'
    for item in versions:
        text += '\n'+item['shot']+'：`'+item['image_sha256']+'`；说明来源：'+item['description_basis']+'。\n'
        for change in item.get('changes', []):
            text += '\n修订意图：'+change.get('intent', '替换图片；旧请求未记录修订意图文本。')+'\n'
    return text


def write_entry(directory, plan, summary, reports):
    directory = Path(directory)
    record = human_review(plan, summary, reports)
    (directory/'human-review.json').write_text(canonical(record))
    (directory/'lineage.json').write_text(canonical(summary['delivery_details']))
    (directory/'repair-groups.json').write_text(canonical(review_policy.repair_groups(summary['acceptance'], reports)))
    esc = html.escape
    parts = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>'+esc(plan['title'])+' · StoryGen 交付</title>',
        '<style>body{max-width:960px;margin:36px auto;padding:0 24px;font:15px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;color:#222;background:#fafaf8}h1{font-size:26px}h2{font-size:19px;margin-top:28px}video{max-height:65vh;max-width:100%;background:#111}code{overflow-wrap:anywhere;font-size:12px}.card{background:white;border:1px solid #ddd;padding:16px;margin:14px 0;border-radius:8px}textarea{width:95%;min-height:48px;font:inherit}input,button,select{font:inherit;padding:5px;margin:4px}small{color:#666}a{color:#345}</style>',
        '<h1>'+esc(plan['title'])+'</h1>',
        '<p>'+f"{plan['frames']/plan['fps']:.2f}"+' 秒 · '+esc(summary['acceptance']['status'])+'</p>',
        '<video id="video" controls preload="metadata" src="video.mp4"></video>',
        '<p><a href="storyboard.md">最终分镜</a> · <a href="manifest.json">Manifest</a> · <a href="evidence.json">原始证据</a> · <a href="lineage.json">版本 / 提示词链</a> · <a href="repair-groups.json">修复分组</a></p>',
        '<p>候选 <code>'+esc(summary['candidate'])+'</code><br>视频 SHA-256 <code>'+esc(summary.get('video_sha256') or '尚未渲染')+'</code></p>',
        '<div class="card">开放修复原因：'+esc(canonical(summary['acceptance'].get('reasons', [])))+'<br>正式发布保留项：'+esc(', '.join(summary.get('release_blockers', [])) or '无')+'</div>',
        '<p>accepted_preview 是预览验收结果；REVIEW_REQUIRED 是任务状态；Release 是全部必要证据满足后的正式发布。本页不会改变这些含义。</p>',
        '<h2>保留说明</h2><div class="card">'+esc(canonical(summary['acceptance'].get('notes', [])))+'</div>',
        '<h2>人工听感 / ASR 复核</h2><p>时间来自真实字幕区间，不冒充词级精确定位。片段复核不等于全片听感通过。</p>',
        '<label>审阅者 <input id="reviewer" placeholder="姓名或工作标识"></label>']
    for cue in record['cues']:
        ident = cue['id']
        link = ('<a href="video.mp4#t='+str(cue['start_seconds'])+','+str(cue['end_seconds'])+'" target="_blank">播放相关片段 '+str(cue['start_seconds'])+'–'+str(cue['end_seconds'])+'s</a>') if cue['start_seconds'] is not None else '尚未定位'
        parts += ['<div class="card"><strong>'+esc(cue['expected']+' → '+cue['observed'])+'</strong> · '+link,
            '<p><label><input type="checkbox" id="heard-'+ident+'">我已实际听过该片段</label><select id="decision-'+ident+'"><option value="">尚未审阅</option><option value="acceptable_difference">可接受差异</option><option value="needs_change">需要修改</option><option value="uncertain">仍不能判断</option></select></p>',
            '<textarea id="note-'+ident+'" placeholder="记录实际听到的内容和判断理由"></textarea></div>']
    parts += ['<button id="save">保存人工审阅记录</button><p><small>记录绑定当前候选与视频哈希，属于人工自述，不自动修改 acceptance、listening 或 Release。</small></p>',
              '<script type="application/json" id="record">'+canonical(record).replace('<', '\\u003c')+'</script>']
    parts += [REVIEW_SCRIPT, '</html>']
    (directory/'START_HERE.html').write_text('\n'.join(parts))


REVIEW_SCRIPT = r"""<script>
const record=JSON.parse(document.getElementById('record').textContent);
document.getElementById('save').onclick=()=>{
 const name=document.getElementById('reviewer').value.trim();
 for(const cue of record.cues){cue.listened=document.getElementById('heard-'+cue.id).checked;cue.decision=document.getElementById('decision-'+cue.id).value||null;cue.note=document.getElementById('note-'+cue.id).value}
 if(!name || !record.cues.some(c=>c.listened&&c.decision)){alert('请填写审阅者，并实际听过至少一个片段后记录判断。');return}
 if(record.cues.some(c=>c.decision&&!c.listened)){alert('不能为尚未听过的片段填写听感判断。');return}
 record.reviewer=name;record.reviewed_at=new Date().toISOString();
 const blob=new Blob([JSON.stringify(record,null,2)],{type:'application/json'}),a=document.createElement('a');
 a.href=URL.createObjectURL(blob);a.download='human-review-'+record.candidate.slice(0,12)+'-'+Date.now()+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)
};
</script>"""
