"""Export the selected candidate and its exact evidence as an immutable preview."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from harness import media, handoff
from harness.store import Conflict, canonical, digest

# 只决定是否列为待修项，不决定是否隐瞒转写差异。
ASR_FLOOR = .85
MOTION_SCOPE = '运镜通过只表示采样帧的相机变换一致'
AUDIO_SCOPE = '响度通过只表示成片响度在计量区间内'
DEFAULT_SECONDS = (60, 90)


def issues(reports):
    result = []
    for kind, report in reports.items():
        audit = report.get('contract_audit', {})
        if audit.get('status') not in {None, 'passed'}:
            result.append({'kind': 'state_contract', 'action': 'amend_contract', 'details': audit.get('issues', [])})
        missing = []
        for observation in report.get('observations', []):
            if observation.get('status') != 'passed':
                missing.append(observation)
        if missing:
            result.append({'kind': kind, 'action': 'inspect_native' if all(o.get('status') == 'uncertain' for o in missing) else 'revise_candidate',
                           'observations': missing})
        elif report.get('status') not in {'passed', 'not_applicable'}:
            reason = report.get('reason', '')
            if kind == 'asr' and report.get('status') == 'uncertain':
                sample = ', '.join(f'{e["expected"]}→{e["observed"]}' for e in report.get('edits', [])[:6])
                reason = (f'transcript differs in {len(report.get("edits", []))} places (similarity '
                          f'{report.get("similarity", 0):.3f}), e.g. {sample}; homophones are expected and not re-voiced')
            result.append({'kind': kind, 'action': 'retry_asr' if kind == 'asr' and report.get('status') == 'not_run' else 'requires_capability_or_review',
                           'status': report.get('status'), 'reason': reason})
    return result


def _shot_of(plan, ident):
    """Map any observation id (shot, caption or state probe) to the shot on screen."""
    if ident.startswith('shot-'):
        return ident.split(':')[0]
    frame = media.observations(plan).get(ident)
    if frame is None:
        return None
    return next((s['id'] for s in plan['shots'] if s['start'] <= frame < s['end']), None)


def acceptance(reports, plan, seconds, released):
    """The controller's verdict on whether this preview meets the brief. Listening stays not_run."""
    if released:
        return {'status': 'released', 'reasons': [], 'incomplete': []}
    reasons, incomplete = [], []

    def status(kind):
        report = reports.get(kind)
        if report is None or report.get('status') == 'not_run':
            incomplete.append({'kind': kind, 'reason': (report or {}).get('reason', 'not recorded')})
            return None
        return report['status']

    for kind in ('technical', 'motion', 'audio'):
        value = status(kind)
        if value not in {None, 'passed'}:
            reasons.append({'kind': kind, 'action': 'report_harness_problem', 'detail': reports[kind].get('errors') or value})
    notes = []
    identity = reports.get('identity') or {}
    if identity.get('status') == 'uncertain':
        rows = identity.get('observations', [])
        confirmed = {r['character'] for r in rows if r.get('status') == 'passed'}
        cast = {r['character'] for r in rows}
        # A back view or a hidden face cannot be compared; that is not drift if the same person is confirmed elsewhere.
        if rows and not any(r.get('status') == 'failed' or r.get('disputed') for r in rows) and cast <= confirmed:
            notes += [{'kind': 'identity', 'shot': r['shot'], 'detail': f'{r["character"]} not comparable here: {r.get("evidence", "")}'}
                      for r in rows if r.get('status') != 'passed']
    for kind, allowed in (('visual', {'passed'}), ('state', {'passed'}), ('identity', {'passed', 'not_applicable'})):
        value = status(kind)
        if value is None or value in allowed or (kind == 'identity' and notes):
            continue
        for row in reports[kind].get('observations', []):
            if row.get('status') == 'passed':
                continue
            shot = row.get('shot') or _shot_of(plan, row['id'])
            if kind == 'visual':
                action = {'caption': 'revise_captions', 'camera': 'revise_camera'}.get(row.get('category'), 'replace_image')
                detail = row.get('defect', '')
            elif kind == 'identity':
                action, detail = 'replace_image', f'{row.get("character")}: {row.get("match")} / {row.get("evidence", "")}'
            else:
                action = 'replace_image' if row.get('status') == 'failed' else 'inspect_or_replace_image'
                detail = f'{row.get("fact")}: saw {row.get("visibility")} {row.get("value", "")!r} ({row.get("reason")})'
            if row.get('disputed'):
                action, detail = 'resolve_observation', '同帧事实冲突仍未解决，需要非参与者复查；不授权重画。'
            reasons.append({'kind': kind, 'action': action, 'shot': shot, 'id': row['id'], 'status': row.get('status'), 'detail': detail})
        if not reports[kind].get('observations'):
            reasons.append({'kind': kind, 'action': 'report_harness_problem', 'detail': reports[kind].get('reason', value)})
    audit = reports.get('state', {}).get('contract_audit', {})
    if reports.get('state', {}).get('status') not in {None, 'not_run'} and audit.get('status') != 'passed':
        reasons.append({'kind': 'state_contract', 'action': 'amend_contract', 'detail': audit.get('issues', [])})
    asr = status('asr')
    if asr == 'uncertain':
        report = reports['asr']
        edits = report.get('edits', [])
        sample = ', '.join(f'{e["expected"]}→{e["observed"]}' for e in edits[:6])
        notes.append({'kind': 'asr', 'similarity': report.get('similarity', 0), 'edits': edits[:6],
                      'detail': (f'transcript similarity {report.get("similarity", 0):.3f}; edits: '
                                 f'{sample or "edit evidence missing"}; 同音不重配，不能说成没有差异。')})
        if not edits:
            incomplete.append({'kind': 'asr', 'reason': 'Uncertain transcript has no edit evidence'})
    if asr == 'uncertain' and reports['asr'].get('similarity', 0) < ASR_FLOOR:
        reasons.append({'kind': 'asr', 'action': 'report_harness_problem',
                        'detail': f'transcript similarity {reports["asr"].get("similarity", 0):.3f} is below {ASR_FLOOR}'})
    elif asr not in {None, 'passed', 'uncertain'}:
        reasons.append({'kind': 'asr', 'action': 'report_harness_problem', 'detail': asr})
    duration = plan['frames'] / plan['fps']
    if not seconds[0] <= duration <= seconds[1]:
        reasons.append({'kind': 'duration', 'action': 'new_story', 'detail': f'{duration:.1f} s outside {seconds[0]}-{seconds[1]} s'})
    listening_report = reports.get('listening') or {}
    listening_status = listening_report.get('status', 'not_run')
    # Preview may proceed without listening; only formal release requires passed.
    incomplete = [i for i in incomplete if i['kind'] != 'listening']
    if listening_status == 'failed':
        reasons.append({'kind': 'listening', 'action': 'report_harness_problem',
                        'detail': listening_report.get('heard_description') or listening_report.get('reason') or 'listening failed'})
    verdict = 'incomplete' if incomplete else ('needs_revision' if reasons else 'accepted_preview')
    if listening_status == 'passed':
        listening_note = 'passed: configured command adapter accepted the finished mix'
    elif listening_status == 'failed':
        listening_note = 'failed: configured command adapter rejected the finished mix'
    elif listening_status == 'uncertain':
        listening_note = 'uncertain: configured command adapter could not decide'
    else:
        listening_note = 'not_run: no qualified listening adapter; this is not a pass'
    return {'status': verdict, 'reasons': reasons, 'incomplete': incomplete, 'notes': notes,
            'listening': listening_note,
            'duration_seconds': round(duration, 2)}


def storyboard(plan, summary):
    lines = ['# '+plan['title'], '', f'时长 {plan["frames"]/plan["fps"]:.1f} 秒，{len(plan["shots"])} 个镜头，1080×1920。',
             f'验收：{summary["acceptance"]["status"]}。听感：{summary["acceptance"].get("listening", "not_run")}。', '', '## 故事', '', plan['narration'], '',
             '## 分镜', '', '| 镜头 | 时间 | 人物 | 画面应当成立的状态 |', '| --- | --- | --- | --- |']
    for shot in plan['shots']:
        span = f'{shot["start"]/plan["fps"]:.1f}–{shot["end"]/plan["fps"]:.1f}s'
        lines.append(f'| {shot["id"]} | {span} | {"、".join(shot.get("characters", [])) or "—"} | {shot["expectation"]} |')
    lines += ['', '## 检查', '']
    for kind, value in sorted(summary['checks'].items()):
        scope = ''
        if value == 'passed' and kind in {'motion', 'audio'}:
            scope = ' — ' + (MOTION_SCOPE if kind == 'motion' else AUDIO_SCOPE)
            original = summary.get('check_scopes', {}).get(kind)
            if original:
                scope += '；' + original
        lines.append(f'- {kind}: {value}{scope}')
    for reason in summary['acceptance']['reasons']:
        lines.append(f'- 待修 {reason.get("shot") or reason["kind"]}: {reason["action"]} — {reason.get("detail")}')
    for note in summary['acceptance'].get('notes', []):
        lines.append(f'- 备注 {(note.get("shot") or note["kind"])}: {note["detail"]}')
    return '\n'.join(lines)+'\n'


def preflight_acceptance(store, candidate_plan, reports, plan):
    """A blocked replacement has no new video. Keep it revisable and explicitly unaccepted."""
    from harness import story_state
    report = reports.get('state_preflight') or {}
    subset = story_state.for_shots(plan, candidate_plan['changed_shots'])
    if report.get('contract_hash') != story_state.key(subset['state_contract']):
        raise Conflict('Unbound pre-render state contract')
    recomputed = story_state.assess(subset, report.get('observations', []))
    for observation in recomputed['observations']:
        view = observation['id'].rsplit(':', 1)[0]
        sample = report.get('samples', {}).get(view)
        if sample is None or observation.get('source_hash') != digest(sample):
            raise Conflict('Unbound pre-render state sample')
    reasons = [{'kind': 'state_preflight', 'action': 'replace_image' if row['status'] == 'failed' else 'inspect_or_replace_image',
                'shot': row['shot'], 'id': row['id'], 'status': row['status'],
                'detail': f'静帧状态失败（未进入 Metal）：{row["fact"]} / {row["reason"]}'}
               for row in recomputed['observations'] if row['status'] != 'passed']
    if not reasons:
        raise Conflict('Blocked static candidate has no unresolved state observation')
    return {'status': 'needs_revision', 'reasons': reasons, 'notes': [],
            'incomplete': [{'kind': 'final_media_checks', 'reason': 'Static state gate stopped before Metal'}],
            'listening': 'not_run: no qualified listening adapter; this is not a pass'}


def _completion(acceptance, blockers):
    """Derived from evidence. An agent cannot write this field."""
    status = acceptance.get('status')
    if status == 'accepted_preview':
        action, done = 'deliver_preview', 'complete'
    elif status == 'needs_revision':
        action, done = 'revise', 'needs_revision'
    elif status == 'incomplete':
        action, done = 'resume', 'incomplete'
    else:
        action, done = 'report', status or 'unknown'
    return {'goal': 'preview', 'status': done, 'action': action, 'quality': status,
            'release_blockers': list(blockers)}


def export(store, job):
    """Do not select the newest rejected proposal or reuse another file's report."""
    _, selection = store.selection(job, 'candidate-selection')
    if not selection:
        return None
    candidate = selection['artifacts']['candidate']
    plan = store.read_json(candidate)
    render_plan = store.read_json(plan['artifacts']['render_plan'])
    with store.connection() as db:
        rows = list(db.execute('SELECT kind,artifact FROM evidence WHERE candidate=?', (candidate,)))
        released = db.execute('SELECT manifest FROM releases WHERE job=? AND candidate=?', (job, candidate)).fetchone()
        spec = json.loads(db.execute('SELECT spec FROM jobs WHERE id=?', (job,)).fetchone()['spec'])
    reports = {row['kind']: store.read_json(row['artifact']) for row in rows}
    if plan.get('scope') == 'pre_render_revision':
        # No decoded candidate yet; standard previews use Store.bind_evidence below.
        for kind, report in reports.items():
            if report.get('subject') != candidate or report.get('kind') != kind:
                raise Conflict('Evidence subject/type mismatch')
    summary = {'job': job, 'candidate': candidate, 'video_sha256': plan['artifacts'].get('video'),
               'disposition': 'release' if released else 'preview',
               'checks': {kind: report['status'] for kind, report in reports.items()},
               'issues': issues(reports), 'evidence': {row['kind']: row['artifact'] for row in rows},
               'check_scopes': {kind: '；'.join(str(report[field]) for field in ('method', 'scope') if report.get(field))
                                for kind, report in reports.items()
                                if kind in {'motion', 'audio'} and (report.get('scope') or report.get('method'))}}
    if 'state' in reports:
        summary['checks']['state_contract'] = reports['state'].get('contract_audit', {}).get('status', 'not_run')
    summary['acceptance'] = acceptance(reports, render_plan, spec.get('seconds', DEFAULT_SECONDS), bool(released))
    if plan.get('scope') == 'pre_render_revision' and not summary['video_sha256']:
        # This candidate contains new stills, NOT a relabelled copy of its parent's video.
        summary['acceptance'] = preflight_acceptance(store, plan, reports, render_plan)
        summary['binding'] = {'status': 'not_run', 'reason': 'No rendered media; static state gate stopped the revision'}
        summary['release_blockers'] = ['pre_render_state', 'final_media_checks', 'listening']
    else:
        try:
            bound = store.bind_evidence(job, candidate)
            summary['binding'] = {'status': 'passed'}
            summary['release_blockers'] = [kind for kind in sorted(bound['required'])
                                           if reports[kind].get('status') != 'passed']
        except (Conflict, OSError) as exc:
            if released:
                raise  # A damaged formal release must not be repackaged as healthy.
            summary['binding'] = {'status': 'failed', 'reason': str(exc)}
            summary['release_blockers'] = ['evidence_binding']
            verdict = summary['acceptance']
            if verdict['status'] == 'accepted_preview':
                verdict['status'] = 'needs_revision'
            verdict['reasons'].append({'kind': 'evidence_binding', 'action': 'report_harness_problem', 'detail': str(exc)})
    summary['completion'] = _completion(summary['acceptance'], summary.get('release_blockers', []))
    summary['delivery_details'] = handoff.describe(store, candidate, render_plan, reports)
    summary['duration_seconds'] = render_plan['frames']/render_plan['fps']
    summary['open_reasons'] = summary['acceptance'].get('reasons', [])
    parent = store.root/'deliveries'/job
    parent.mkdir(parents=True, exist_ok=True)
    # Evidence and release status are immutable versions of the same candidate.
    version = hashlib.sha256(canonical(summary).encode()).hexdigest()
    destination = parent/(candidate+'-'+version[:16])
    if destination.exists():
        if summary['video_sha256'] and digest(destination/'video.mp4') != summary['video_sha256']:
            raise ValueError('Exported video corrupted')
        saved = json.loads((destination/'manifest.json').read_text())
        if saved != summary:
            raise ValueError('Export manifest changed')
        return dict(summary, directory=str(destination), video=str(destination/'video.mp4') if summary['video_sha256'] else None)
    temporary = Path(tempfile.mkdtemp(prefix='.export-', dir=parent))
    try:
        if summary['video_sha256']:
            shutil.copyfile(store.path(summary['video_sha256']), temporary/'video.mp4')
        (temporary/'manifest.json').write_text(canonical(summary))
        (temporary/'evidence.json').write_text(canonical(reports))
        (temporary/'story.txt').write_text(render_plan['narration'])
        (temporary/'storyboard.md').write_text(handoff.storyboard(render_plan, summary))
        handoff.write_entry(temporary, render_plan, summary, reports)
        (temporary/'README.txt').write_text('Open START_HERE.html. This is a '+summary['disposition']+'. Read manifest.json for actual checks and unresolved issues.\n')
        for path in temporary.iterdir():
            path.chmod(0o444)
        try:
            os.rename(temporary, destination)
        except OSError:
            if not destination.exists():
                raise
            if ((summary['video_sha256'] and digest(destination/'video.mp4') != summary['video_sha256']) or
                    json.loads((destination/'manifest.json').read_text()) != summary):
                raise ValueError('Concurrent export mismatch')
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return dict(summary, directory=str(destination), video=str(destination/'video.mp4') if summary['video_sha256'] else None)
