#!/usr/bin/env python3
"""Read-only attachment replay. Decode is NOT perceptual or model verification."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess
import time


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def run(argv, timeout=180):
    started = time.monotonic()
    result = subprocess.run([str(x) for x in argv], capture_output=True, text=True, timeout=timeout)
    return {'command': [str(x) for x in argv], 'returncode': result.returncode,
            'stdout': result.stdout, 'stderr': result.stderr, 'seconds': round(time.monotonic()-started,3)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-root', default='.')
    parser.add_argument('--output', required=True)
    parser.add_argument('--decode', action='store_true')
    args = parser.parse_args()
    root, output = Path(args.project_root).resolve(), Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    pairs = [('lamp-v1-preview.mp4','lamp-v1-qa.json'),
             ('ticket-v1-preview.mp4','ticket-v1-qa.json'),
             ('第七次停摆-轻量预览.mp4','seventh-harness-v1-qa.json')]
    report = {'scope':'read-only supplied bytes; no native host, ASR or listening run', 'videos':[], 'assets':[]}
    for video_name, qa_name in pairs:
        path = root/'previews'/video_name
        qa = json.loads((root/'previews'/qa_name).read_text())
        probe = run(['ffprobe','-v','error','-show_streams','-show_format','-of','json',path])
        row = {'file':video_name,'sha256':sha(path),'probe':probe,'qa_file':qa_name,
               'historical_qa_subject_sha256':qa['video_sha256'],
               'qa_bound_to_these_bytes':sha(path)==qa['video_sha256']}
        row['historical_visual_observations'] = dict(Counter(o['status'] for o in qa['reports']['visual']['observations']))
        row['historical_observations_are_new_quality_results'] = False
        if args.decode:
            row['full_decode'] = run(['ffmpeg','-v','error','-xerror','-err_detect','explode','-i',path,
                                     '-map','0:v:0','-map','0:a:0?','-f','null','-'])
        report['videos'].append(row)
    for path in sorted((root/'example/assets').iterdir()):
        if path.is_file():
            value = sha(path)
            report['assets'].append({'file':str(path.relative_to(root)),'sha256':value,'hash_name_matches':path.name==value})
    plan = json.loads((root/'example/render-plan.json').read_text())
    report['example_plan'] = {'shots':len(plan['shots']),'captions':len(plan['captions']),
                              'frames':plan['frames'],'source_sha256':sha(root/'example/render-plan.json')}
    # Explicit n/frame selection preserves actual pixels; no image generation or scale filter.
    report['frame_extracts'] = []
    for video, frame in [('lamp-v1-preview.mp4',50),('lamp-v1-preview.mp4',350),('第七次停摆-轻量预览.mp4',1255)]:
        dest = output/(('lamp' if video.startswith('lamp') else 'watch')+f'-native-frame-{frame}.png')
        result = run(['ffmpeg','-v','error','-y','-i',root/'previews'/video,
                      '-vf',f'select=eq(n\\,{frame})','-frames:v','1',dest])
        report['frame_extracts'].append({'video':video,'frame':frame,'command_result':result,
                                         'output':str(dest),'sha256':sha(dest) if dest.exists() else None})
    report['checks_passed'] = (all(a['hash_name_matches'] for a in report['assets']) and
                              all(v['probe']['returncode']==0 and v.get('full_decode',{}).get('returncode',0)==0 for v in report['videos']) and
                              all(e['command_result']['returncode']==0 for e in report['frame_extracts']))
    report['warnings'] = ['Historical QA belongs to different video bytes: '+v['file']
                          for v in report['videos'] if not v['qa_bound_to_these_bytes']]
    (output/'media-replay.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    print(json.dumps({k:report[k] for k in ['scope','checks_passed','warnings']},ensure_ascii=False,indent=2))
    raise SystemExit(0 if report['checks_passed'] else 1)


if __name__ == '__main__':
    main()
