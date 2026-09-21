"""Resume FFmpeg encoding from an already prepared and hash-checked version."""
import argparse
import json
import subprocess
import time
import uuid
from pathlib import Path
from film import ROOT, digest
from render_lock import acquire_version_lock

parser = argparse.ArgumentParser()
parser.add_argument('version')
args = parser.parse_args()
version = args.version
render_guard = acquire_version_lock(ROOT, version)
folder = ROOT / 'versions' / version
manifest = json.loads((folder / 'manifest.json').read_text())
for name, expected in manifest['assets'].items():
    if digest(ROOT / 'assets' / (name + '.png')) != expected:
        raise ValueError('Changed source image: ' + name)
for field, filename in [('source_sha256', 'narration.txt'), ('audio_sha256', 'narration.wav'), ('music_sha256', 'music.wav')]:
    if digest(ROOT / filename) != manifest[field]:
        raise ValueError('Changed production input: ' + filename)
command_path = folder / 'native/command.json'
command = json.loads(command_path.read_text())
if command[0] != 'ffmpeg' or not command[-1].endswith('.partial.mp4') or Path(command[-1]).parent != ROOT:
    raise ValueError('Unexpected saved renderer command')
temporary = ROOT / f'film-{version}.{uuid.uuid4().hex}.partial.mp4'
command[-1] = str(temporary)
# FFmpeg duration options require a leading zero.
index = command.index('-filter_complex') + 1
command[index] = command[index].replace(':d=.6,', ':d=0.6,')
command_path.write_text(json.dumps(command, ensure_ascii=False, indent=2))
started = time.monotonic()
process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
last = -30
for line in process.stdout:
    if line.startswith('out_time_us='):
        value = line.strip().split('=')[1]
        if value.isdigit() and int(value)/1e6-last >= 30:
            last = int(value)/1e6
            print(f'Native {version}: {last:.0f}s', flush=True)
if process.wait():
    raise RuntimeError('FFmpeg encoding failed')
video = ROOT / f'film-{version}.mp4'
temporary.replace(video)
p = manifest['project'];t = manifest['timeline']
report = {'version': version, 'file': str(video), 'size': [manifest['width'], round(manifest['width']*16/9/2)*2],
          'duration': round(t[-1]['end']*p['fps'])/p['fps'], 'frames': round(t[-1]['end']*p['fps']),
          'scenes': len(t), 'visual_shots': sum(len(s['visual_beats']) for s in t),
          'image_count': len(manifest['assets']), 'caption_count': sum(len(s['captions']) for s in t),
          'renderer': 'FFmpeg native filters / Apple VideoToolbox',
          'camera': 'continuous 24-second sinusoidal 1.015-1.065 zoom; focus 0.5,0.4',
          'transitions': 'straight cuts; global fade in/out', 'wall_seconds': time.monotonic()-started,
          'provider': 'built-in image_gen', 'model': 'not exposed by tool',
          'tts': 'Edge TTS / zh-CN-YunxiNeural / +8%', 'sha256': digest(video),
          'manifest': str(folder/'manifest.json'), 'recovery': 'encode resumed from verified prepared image and caption streams'}
(ROOT / f'render-{version}.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(video, flush=True)
