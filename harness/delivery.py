"""Export the selected candidate and its exact evidence as an immutable preview."""
import json
import os
from pathlib import Path
import shutil
import tempfile

import hashlib

from harness.store import canonical, digest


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
            result.append({'kind': kind, 'action': 'retry_asr' if kind == 'asr' and report.get('status') == 'not_run' else 'requires_capability_or_review',
                           'status': report.get('status'), 'reason': report.get('reason', '')})
    return result


def export(store, job):
    """Do not select the newest rejected proposal or reuse another file's report."""
    _, selection = store.selection(job, 'candidate-selection')
    if not selection:
        return None
    candidate = selection['artifacts']['candidate']
    plan = store.read_json(candidate)
    with store.connection() as db:
        rows = list(db.execute('SELECT kind,artifact FROM evidence WHERE candidate=?', (candidate,)))
        released = db.execute('SELECT manifest FROM releases WHERE job=? AND candidate=?', (job, candidate)).fetchone()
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
