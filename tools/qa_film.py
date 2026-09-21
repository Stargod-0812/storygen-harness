"""Check a version against its immutable manifest and export portrait review sheets."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess

from PIL import Image, ImageDraw, ImageOps

from film import ROOT, norm
from storygen.render import probe


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--version', required=True)
    args = parser.parse_args()
    manifest = json.loads((ROOT / 'versions' / args.version / 'manifest.json').read_text())
    timeline = manifest['timeline']
    video = ROOT / f'film-{args.version}.mp4'
    media = probe(video)
    v = next(s for s in media['streams'] if s['codec_type'] == 'video')
    a = next(s for s in media['streams'] if s['codec_type'] == 'audio')
    errors = []
    if (v['width'], v['height']) != (manifest['width'], round(manifest['width'] * 16 / 9 / 2) * 2):
        errors.append('Incorrect portrait resolution')
    if v['codec_name'] != 'h264' or a['codec_name'] != 'aac':
        errors.append('Incorrect codec')
    if abs(float(v['duration']) - timeline[-1]['end']) > .07:
        errors.append('Video/timeline duration mismatch')
    if abs(float(v['duration']) - float(a['duration'])) > .1:
        errors.append('Audio/video duration mismatch')
    for name, expected in manifest['assets'].items():
        path = ROOT / 'assets' / (name + '.png')
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            errors.append('Asset changed: ' + name)
        with Image.open(path) as image:
            if image.width < 720 or image.height < 1280:
                errors.append('Low-resolution portrait: ' + name)
    captions = [c for scene in timeline for c in scene['captions']]
    source = ''.join(scene['lines'][0] for scene in timeline)
    if norm(source) != norm(''.join(c['text'] for c in captions)):
        errors.append('Missing or reordered caption text')
    for scene in timeline:
        for caption in scene['captions']:
            if not scene['start'] <= caption['start'] < caption['end'] <= scene['end'] + .001:
                errors.append('Caption outside scene')
    for previous, following in zip(timeline, timeline[1:]):
        if abs(previous['end'] - following['start']) > .001:
            errors.append('Scene timing gap')
    out = ROOT / 'qa' / args.version
    out.mkdir(parents=True, exist_ok=True)
    samples = []
    for scene in timeline:
        duration = scene['end'] - scene['start']
        beats = scene['visual_beats']
        for index, beat in enumerate(beats):
            start = scene['start'] + duration * beat['fraction']
            end = scene['start'] + duration * (beats[index + 1]['fraction'] if index + 1 < len(beats) else 1)
            sample = (start + end) / 2
            samples.append({'time': sample, 'scene': scene['id'], 'asset': beat['asset']})
    numerator, denominator = map(int, v['avg_frame_rate'].split('/'))
    fps = numerator / denominator
    selected = [round(item['time'] * fps) for item in samples]
    if len(set(selected)) != len(selected):
        raise ValueError('Two review samples target the same frame')
    expression = '+'.join(f'eq(n,{frame})' for frame in selected)
    # Decode every video and audio frame, and capture all review samples in one pass.
    subprocess.run(['ffmpeg', '-v', 'error', '-xerror', '-y', '-hwaccel', 'videotoolbox',
                    '-i', str(video), '-map', '0:v:0', '-vf',
                    f"select='{expression}',scale=216:384", '-fps_mode', 'vfr', '-q:v', '3',
                    '-start_number', '0', str(out / 'frame-%03d.jpg'),
                    '-map', '0:a:0', '-f', 'null', '-'], check=True)
    if len(list(out.glob('frame-*.jpg'))) != len(samples):
        raise ValueError('Review frame extraction is incomplete')
    for page_start in range(0, len(samples), 20):
        group = samples[page_start:page_start + 20]
        sheet = Image.new('RGB', (880, 412 * math.ceil(len(group) / 4)), '#12171c')
        draw = ImageDraw.Draw(sheet)
        for number, item in enumerate(group):
            frame = out / f'frame-{page_start + number:03}.jpg'
            with Image.open(frame) as image:
                sheet.paste(image, (number % 4 * 220, number // 4 * 412))
            draw.text((number % 4 * 220 + 4, number // 4 * 412 + 386),
                      f"{item['time']:.1f}s {item['asset']}", fill='white')
        sheet.save(out / f'contact-{page_start // 20 + 1}.jpg')
    report = {'passed': not errors, 'errors': errors, 'duration': media['format']['duration'],
              'width': v['width'], 'height': v['height'], 'fps': v['avg_frame_rate'],
              'frames': v.get('nb_frames'), 'audio_duration': a['duration'],
              'captions': len(captions), 'shots': len(samples),
              'independent_images': len(manifest['assets']), 'full_decode': 'passed',
              'sampled_all_visual_beats': True, 'audio_listening': 'not_performed',
              'independent_asr': 'not_performed', 'visual_review': 'pending'}
    (out / 'checks.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    (out / 'samples.json').write_text(json.dumps(samples, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if errors:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
