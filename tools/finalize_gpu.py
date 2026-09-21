"""Validate production inputs, mux GPU-rendered frames with sound, and publish locally."""
import json
from pathlib import Path
import subprocess
import uuid
import argparse

from film import ROOT, digest
from render_lock import acquire_version_lock
from storygen.render import probe

parser = argparse.ArgumentParser()
parser.add_argument('--source', default='silent-gpu-02.mp4')
args = parser.parse_args()
lock = acquire_version_lock(ROOT, 'final')
folder = ROOT / 'versions/final'
manifest = json.loads((folder / 'manifest.json').read_text())
for name, expected in manifest['assets'].items():
    if digest(ROOT / 'assets' / (name + '.png')) != expected:
        raise ValueError('Asset changed: ' + name)
for key, name in [('source_sha256', 'narration.txt'), ('audio_sha256', 'narration.wav'), ('music_sha256', 'music.wav')]:
    if digest(ROOT / name) != manifest[key]:
        raise ValueError('Production input changed: ' + name)
source = folder / args.source
v = next(s for s in probe(source)['streams'] if s['codec_type'] == 'video')
if (v['width'], v['height'], int(v['nb_frames'])) != (1080, 1920, 15569):
    raise ValueError('Unexpected GPU output dimensions/frame count')
temporary = ROOT / ('film-final.' + uuid.uuid4().hex + '.partial.mp4')
filters = ('[1:a]asplit=2[voice][sc];[2:a]volume=.19[m];'
           '[m][sc]sidechaincompress=threshold=.025:ratio=6:attack=20:release=350[duck];'
           '[voice][duck]amix=inputs=2:duration=first:normalize=0,alimiter=limit=.89[a]')
command = ['ffmpeg', '-v', 'error', '-y', '-i', str(source), '-i', str(ROOT/'narration.wav'),
           '-i', str(ROOT/'music.wav'), '-filter_complex', filters, '-map', '0:v:0', '-map', '[a]',
           '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-t', str(15569/30),
           '-metadata', 'title=第七次停摆', '-movflags', '+faststart', str(temporary)]
(folder / 'mux-command.json').write_text(json.dumps(command, ensure_ascii=False, indent=2))
subprocess.run(command, check=True)
video = ROOT / 'film-final.mp4'
temporary.replace(video)
manifest['final_execution'] = {'renderer': 'Metal CoreImage + AVAssetWriter H264; FFmpeg audio mix/mux',
    'gpu_source_sha256': digest(Path('tools/gpu_render.swift')),
    'gpu_binary_sha256': digest(Path('tools/.gpu-render')),
    'gpu_job_sha256': digest(folder/'gpu-job.json'),
    'mux_script_sha256': digest(Path('tools/finalize_gpu.py')),
    'mux_command': str(folder/'mux-command.json'), 'silent_video_sha256': digest(source),
    'camera': 'continuous 24-second sinusoidal zoom, 1.015–1.065; focus 0.5,0.4',
    'transitions': 'straight cuts; global fade in/out'}
(folder/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
report = {'version':'final','file':str(video),'size':[1080,1920],'duration':15569/30,'frames':15569,
          'scenes':62,'visual_shots':78,'image_count':29,'caption_count':144,
          'renderer':manifest['final_execution']['renderer'],'provider':'built-in image_gen',
          'model':'not exposed by tool','tts':'Edge TTS / zh-CN-YunxiNeural / +8%',
          'sha256':digest(video),'manifest':str(folder/'manifest.json'),
          'status':'awaiting final decode and visual QA', 'recovery':'fresh isolated GPU export and unique mux output'}
(ROOT/'render-final.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
print(video)
