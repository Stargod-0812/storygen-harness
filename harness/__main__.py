"""JSON command interface for local production and recovery."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import sys

from harness import media, repair
from harness.reconcile import reconcile as reconcile_effects
from harness.pipeline import Pipeline
from harness.store import Store


def import_legacy(store, root, replacements=None, width=1080):
    root = Path(root).resolve()
    timeline = json.loads((root / 'timeline.json').read_text())
    replacements = replacements or {}
    shots, captions = [], []
    for scene in timeline:
        beats = scene['visual_beats']
        for index, beat in enumerate(beats):
            start = round((scene['start'] + (scene['end'] - scene['start']) * beat['fraction']) * 30)
            end = round((scene['start'] + (scene['end'] - scene['start']) * (beats[index + 1]['fraction'] if index + 1 < len(beats) else 1)) * 30)
            asset = replacements.get(beat['asset'], root / 'assets' / (beat['asset'] + '.png'))
            shots.append({'id': f"{scene['id']}-beat-{index}", 'path': store.put(asset), 'start': start, 'end': end,
                          'camera': beat['camera'], 'expectation': ''.join(scene['lines'])})
        captions.extend({'text': c['text'], 'start': round(c['start'] * 30), 'end': round(c['end'] * 30)} for c in scene['captions'])
    plan = {'title': '第七次停摆', 'width': width, 'height': width * 16 // 9, 'fps': 30,
            'frames': shots[-1]['end'], 'shots': shots, 'captions': captions,
            'narration': ''.join(''.join(s['lines']) for s in timeline),
            'audio': store.put(root / 'narration.wav'), 'music': store.put(root / 'music.wav')}
    media.validate(plan)
    return store.put_json(plan)


def import_plan(store, filename, contract=None):
    path = Path(filename).resolve()
    plan = json.loads(path.read_text())
    if contract:
        plan['state_contract'] = json.loads(Path(contract).read_text())
    media.validate(plan)
    for shot in plan['shots']:
        shot['path'] = store.put(path.parent / shot['path'])
    for field in ('audio', 'music'):
        if plan.get(field):
            plan[field] = store.put(path.parent / plan[field])
    return store.put_json(plan)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', default='.harness')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('doctor')
    sub.add_parser('status')
    admit = sub.add_parser('admit')
    admit.add_argument('story')
    admit.add_argument('--key', required=True)
    admit.add_argument('--max-host-turns', type=int, default=40)
    admit.add_argument('--width', type=int, choices=[540, 1080], default=1080)
    admit.add_argument('--authored', help='JSON shot plan whose images were produced outside the Codex host')
    admit.add_argument('--candidate-preview', action='store_true',
                       help='Render a playable candidate even when formal release gates are unresolved')
    admit.add_argument('--skip-host-observers', action='store_true')
    admit.add_argument('--host-observer-reason', default='')
    legacy = sub.add_parser('import-legacy')
    legacy.add_argument('directory')
    legacy.add_argument('--key', required=True)
    legacy.add_argument('--replace', action='append', default=[], help='asset-id=/absolute/new/image.png')
    imported = sub.add_parser('import-plan')
    imported.add_argument('plan')
    imported.add_argument('--contract')
    imported.add_argument('--key', required=True)
    imported.add_argument('--max-host-turns', type=int, default=100)
    imported.add_argument('--max-repairs', type=int, choices=[0, 1, 2], default=2)
    preflight = sub.add_parser('preflight')
    preflight.add_argument('job')
    run = sub.add_parser('run')
    run.add_argument('job')
    batch = sub.add_parser('batch')
    batch.add_argument('--workers', type=int, choices=[1, 2], default=1)
    for command in ['resume', 'stop', 'cancel', 'inspect-release']:
        item = sub.add_parser(command)
        item.add_argument('job')
    fix = sub.add_parser('repair')
    fix.add_argument('candidate')
    fix.add_argument('action', help='JSON file with an allowlisted repair action')
    fix.add_argument('--key', required=True)
    reconcile = sub.add_parser('reconcile')
    reconcile.add_argument('job')
    args = parser.parse_args()
    store = Store(args.root)
    if args.command == 'doctor':
        result = {'python': sys.version, 'os': platform.platform(), 'sqlite': sqlite3.sqlite_version,
                  'executables': {name: shutil.which(name) for name in ['ffmpeg', 'ffprobe', 'swiftc', 'codex']},
                  'host_binary': os.environ.get('STORYGEN_CODEX', '/Applications/ChatGPT.app/Contents/Resources/codex'),
                  'host_mode': 'builtin-host-turns', 'hard_monetary_cap': False,
                  'perceptual_listening': 'unconfigured', 'temporal_video_observer': 'unconfigured', 'camera_conformance': 'sampled-independent-pixel-check', 'clock_conformance': 'uncertain',
                  'trust_boundary': 'trusted-local-controller; same-user workers are not security sandboxes'}
    elif args.command == 'admit':
        source = Path(args.story)
        if not source.read_text().strip() or args.max_host_turns < 1:
            raise ValueError('Empty story or invalid host budget')
        spec = {'source': store.put(source), 'width': args.width, 'max_host_turns': args.max_host_turns}
        if args.authored:
            authored = json.loads(Path(args.authored).read_text())
            for shot in authored['shots']:
                shot['image'] = store.put(shot['image'])
            spec['authored'] = authored
        if args.candidate_preview:
            spec['candidate_preview'] = True
        if args.skip_host_observers:
            spec['skip_host_observers'] = True
            spec['host_observer_reason'] = args.host_observer_reason or 'Host observers skipped'
        result = {'job': store.admit(args.key, spec)}
    elif args.command == 'import-legacy':
        replacements = dict(value.split('=', 1) for value in args.replace)
        result = {'job': store.admit(args.key, {'plan': import_legacy(store, args.directory, replacements), 'max_host_turns': 45})}
    elif args.command == 'import-plan':
        if args.max_host_turns < 1:
            raise ValueError('Invalid host budget')
        result = {'job': store.admit(args.key, {'plan': import_plan(store, args.plan, args.contract),
                                              'max_host_turns': args.max_host_turns, 'max_repairs': args.max_repairs})}
    elif args.command == 'preflight':
        result = Pipeline(store, args.job).execute(preflight_only=True)
    elif args.command == 'repair':
        result = {'job': repair.admit(store, args.candidate, json.loads(Path(args.action).read_text()), args.key)}
    elif args.command == 'status':
        result = store.list()
    elif args.command == 'run':
        result = Pipeline(store, args.job).execute()
    elif args.command == 'batch':
        jobs = [j['id'] for j in store.list() if j['state'] == 'QUEUED']
        def execute(job):
            try:
                return Pipeline(store, job).execute()
            except Exception as exc:
                return {'job': job, 'error': str(exc)}
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            result = list(pool.map(execute, jobs))
    elif args.command in {'resume', 'stop', 'cancel'}:
        getattr(store, args.command)(args.job)
        result = {'job': args.job, 'action': args.command}
    elif args.command == 'reconcile':
        result = reconcile_effects(store, args.job)
    else:
        with store.connection() as db:
            rows = db.execute('SELECT * FROM releases WHERE job=?', (args.job,)).fetchall()
            result = [store.read_json(r['manifest']) for r in rows]
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
