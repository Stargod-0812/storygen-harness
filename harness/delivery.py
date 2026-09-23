"""Export the selected candidate and its exact evidence as an immutable preview."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from harness import media
from harness.store import canonical, digest

ASR_FLOOR = .85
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
        if rows and not any(r.get('status') == 'failed' for r in rows) and cast <= confirmed:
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
            reasons.append({'kind': kind, 'action': action, 'shot': shot, 'id': row['id'], 'status': row.get('status'), 'detail': detail})
        if not reports[kind].get('observations'):
            reasons.append({'kind': kind, 'action': 'report_harness_problem', 'detail': reports[kind].get('reason', value)})
    audit = reports.get('state', {}).get('contract_audit', {})
    if reports.get('state', {}).get('status') not in {None, 'not_run'} and audit.get('status') != 'passed':
        reasons.append({'kind': 'state_contract', 'action': 'amend_contract', 'detail': audit.get('issues', [])})
    asr = status('asr')
    if asr == 'uncertain' and reports['asr'].get('similarity', 0) < ASR_FLOOR:
        reasons.append({'kind': 'asr', 'action': 'report_harness_problem',
                        'detail': f'transcript similarity {reports["asr"].get("similarity", 0):.3f} is below {ASR_FLOOR}'})
    elif asr not in {None, 'passed', 'uncertain'}:
        reasons.append({'kind': 'asr', 'action': 'report_harness_problem', 'detail': asr})
    duration = plan['frames'] / plan['fps']
    if not seconds[0] <= duration <= seconds[1]:
        reasons.append({'kind': 'duration', 'action': 'new_story', 'detail': f'{duration:.1f} s outside {seconds[0]}-{seconds[1]} s'})
    incomplete = [i for i in incomplete if i['kind'] != 'listening']
    verdict = 'incomplete' if incomplete else ('needs_revision' if reasons else 'accepted_preview')
    return {'status': verdict, 'reasons': reasons, 'incomplete': incomplete, 'notes': notes,
            'listening': 'not_run: no qualified listening adapter; this is not a pass',
            'duration_seconds': round(duration, 2)}


def storyboard(plan, summary):
    lines = ['# '+plan['title'], '', f'时长 {plan["frames"]/plan["fps"]:.1f} 秒，{len(plan["shots"])} 个镜头，1080×1920。',
             f'验收：{summary["acceptance"]["status"]}。听感未执行，这不是正式 Release。', '', '## 故事', '', plan['narration'], '',
             '## 分镜', '', '| 镜头 | 时间 | 人物 | 画面应当成立的状态 |', '| --- | --- | --- | --- |']
    for shot in plan['shots']:
        span = f'{shot["start"]/plan["fps"]:.1f}–{shot["end"]/plan["fps"]:.1f}s'
        lines.append(f'| {shot["id"]} | {span} | {"、".join(shot.get("characters", [])) or "—"} | {shot["expectation"]} |')
    lines += ['', '## 检查', '']
    lines += [f'- {kind}: {value}' for kind, value in sorted(summary['checks'].items())]
    for reason in summary['acceptance']['reasons']:
        lines.append(f'- 待修 {reason.get("shot") or reason["kind"]}: {reason["action"]} — {reason.get("detail")}')
    for note in summary['acceptance'].get('notes', []):
        lines.append(f'- 备注 {note["shot"]}: {note["detail"]}')
    return '\n'.join(lines)+'\n'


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
    for kind, report in reports.items():
        if report.get('subject') != candidate or report.get('kind') != kind:
            raise ValueError('Cannot export unbound evidence')
    summary = {'job': job, 'candidate': candidate, 'video_sha256': plan['artifacts']['video'],
               'disposition': 'release' if released else 'preview',
               'checks': {kind: report['status'] for kind, report in reports.items()},
               'issues': issues(reports), 'evidence': {row['kind']: row['artifact'] for row in rows}}
    if 'state' in reports:
        summary['checks']['state_contract'] = reports['state'].get('contract_audit', {}).get('status', 'not_run')
    summary['acceptance'] = acceptance(reports, render_plan, spec.get('seconds', DEFAULT_SECONDS), bool(released))
    parent = store.root/'deliveries'/job
    parent.mkdir(parents=True, exist_ok=True)
    # Evidence and release status are immutable versions of the same candidate.
    version = hashlib.sha256(canonical(summary).encode()).hexdigest()
    destination = parent/(candidate+'-'+version[:16])
    if destination.exists():
        if digest(destination/'video.mp4') != summary['video_sha256']:
            raise ValueError('Exported video corrupted')
        saved = json.loads((destination/'manifest.json').read_text())
        if saved != summary:
            raise ValueError('Export manifest changed')
        return dict(summary, directory=str(destination), video=str(destination/'video.mp4'))
    temporary = Path(tempfile.mkdtemp(prefix='.export-', dir=parent))
    try:
        shutil.copyfile(store.path(summary['video_sha256']), temporary/'video.mp4')
        (temporary/'manifest.json').write_text(canonical(summary))
        (temporary/'evidence.json').write_text(canonical(reports))
        (temporary/'story.txt').write_text(render_plan['narration'])
        (temporary/'storyboard.md').write_text(storyboard(render_plan, summary))
        (temporary/'README.txt').write_text('This is a '+summary['disposition']+'. Read manifest.json for actual checks and unresolved issues.\n')
        for path in temporary.iterdir():
            path.chmod(0o444)
        try:
            os.rename(temporary, destination)
        except OSError:
            if not destination.exists():
                raise
            if digest(destination/'video.mp4') != summary['video_sha256'] or json.loads((destination/'manifest.json').read_text()) != summary:
                raise ValueError('Concurrent export mismatch')
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return dict(summary, directory=str(destination), video=str(destination/'video.mp4'))
