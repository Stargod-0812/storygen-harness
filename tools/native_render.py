"""Render timed image and caption streams with FFmpeg's native frame filters."""
import json
import math
from pathlib import Path
import subprocess
import time
import uuid

from PIL import Image
from clock_overlay import clock_camera


def concat_file(path, rows, fps):
    lines = ['ffconcat version 1.0']
    for image, frames in rows:
        lines.extend(["file '" + str(image).replace("'", "'\\''") + "'",
                      f'option framerate {fps}', f'duration {frames / fps:.9f}'])
    lines.extend(["file '" + str(rows[-1][0]).replace("'", "'\\''") + "'",
                  f'option framerate {fps}'])
    path.write_text('\n'.join(lines) + '\n')


def render(project, root, timeline, width, version, graphics_class):
    """Keep native frame processing and encode via Apple VideoToolbox."""
    from film import digest
    started = time.monotonic()
    fps = project['fps']
    height = round(width * project['height'] / project['width'] / 2) * 2
    total_frames = round(timeline[-1]['end'] * fps)
    cache = root / 'versions' / version / 'native'
    cache.mkdir(parents=True, exist_ok=True)
    source_cache = root / 'render-cache' / 'pictures'
    source_cache.mkdir(parents=True, exist_ok=True)
    shots = []
    for scene in timeline:
        beats = scene['visual_beats']
        duration = scene['end'] - scene['start']
        for index, beat in enumerate(beats):
            start = round((scene['start'] + duration * beat['fraction']) * fps)
            end = round((scene['start'] + duration * (beats[index + 1]['fraction']
                         if index + 1 < len(beats) else 1)) * fps)
            shots.append(dict(beat, first=start, last=end))
    pictures = None
    source_hashes = {shot['asset']: digest(root / 'assets' / (shot['asset'] + '.png')) for shot in shots}
    for candidate in (root / 'versions').glob('*/manifest.json'):
        cached_stream = candidate.parent / 'native/pictures.ffconcat'
        if not cached_stream.exists() or candidate.parent.name == version:
            continue
        prior = json.loads(candidate.read_text())
        if prior.get('assets') == source_hashes and prior.get('timeline') == timeline:
            if prior.get('code_sha256', {}).get('clock_overlay.py') == digest(Path(__file__).parent / 'clock_overlay.py'):
                pictures = cached_stream
                break
    if pictures is None:
        rows = []
        draw_clock = clock_camera(lambda image, *args: image)
        for index, shot in enumerate(shots):
            path = root / 'assets' / (shot['asset'] + '.png')
            key = digest(path)[:16]
            plain = source_cache / (key + '.ppm')
            clock = shot['camera'].get('clock')
            if not clock:
                if not plain.exists():
                    with Image.open(path) as image:
                        image.convert('RGB').save(plain)
                rows.append((plain, shot['last'] - shot['first']))
                continue
            with Image.open(path) as opened:
                image = opened.convert('RGB')
            # Four clock-hand states per second, matching a mechanical escapement.
            count = math.ceil((shot['last'] - shot['first']) / fps * 4)
            for tick in range(count):
                first = shot['first'] + round(tick * fps / 4)
                last = min(shot['last'], shot['first'] + round((tick + 1) * fps / 4))
                if last <= first:
                    continue
                output = cache / f'clock-{index:03}-{tick:04}.ppm'
                frame = draw_clock(image, (first-shot['first']) / fps, 1, 'push',
                                   image.size, shot['camera'])
                frame.save(output)
                rows.append((output, last-first))
        if sum(frames for _, frames in rows) != total_frames:
            raise ValueError('Picture stream has frame gaps')
        pictures = cache / 'pictures.ffconcat'
        concat_file(pictures, rows, fps)
    print(f'Native {version}: picture stream prepared', flush=True)

    graphics = graphics_class((width, height), project['font'], project)
    captions = [c for s in timeline for c in s['captions']]
    accents = [(round((s['start'] + s.get('accent_at', 0)) * fps),
                round(min(s['end'], s['start'] + s.get('accent_duration', 3.5)) * fps),
                s['accent']) for s in timeline if s.get('accent')]
    boundaries = {0, total_frames}
    for c in captions:
        boundaries.update([round(c['start'] * fps), round(c['end'] * fps)])
    for start, end, _ in accents:
        boundaries.update([start, end])
    points = sorted(boundaries)
    overlays = []
    reused = {}
    for first, last in zip(points, points[1:]):
        if last <= first:
            continue
        midpoint = (first + last) / (2 * fps)
        caption = next((c['text'] for c in captions if c['start'] <= midpoint < c['end']), None)
        accent = next((text for start, end, text in accents if start <= (first+last)/2 < end), None)
        key = (caption, accent)
        if key not in reused:
            output = cache / f'caption-{len(reused):03}.png'
            layer = Image.alpha_composite(graphics.shade, graphics.overlay({}, caption, accent, version))
            layer.save(output, compress_level=1)
            reused[key] = output
            graphics.cache.clear()
        overlays.append((reused[key], last-first))
    subtitle_stream = cache / 'captions.ffconcat'
    concat_file(subtitle_stream, overlays, fps)
    del graphics
    import gc
    gc.collect()
    print(f'Native {version}: {len(reused)} caption plates prepared', flush=True)

    # One continuous native camera avoids resetting motion at paragraph boundaries.
    camera = (f"fps={fps},zoompan=z='1.04+0.025*sin(on/{fps}*PI/12)':"
              f"x='(iw-iw/zoom)*0.5':y='(ih-ih/zoom)*0.4':d=1:s={width}x{height}:fps={fps}")
    filters = (f'[0:v]{camera}[pictures];[1:v]fps={fps}[captions];'
               f'[pictures][captions]overlay=0:0:shortest=1,'
               f'fade=t=in:st=0:d=0.4,fade=t=out:st={total_frames/fps-.6}:d=0.6,'
               'format=yuv420p[v];'
               '[2:a]asplit=2[voice][sc];'
               f'[3:a]volume={project.get("music_volume", .19)}[music];'
               '[music][sc]sidechaincompress=threshold=.025:ratio=6:attack=20:release=350[duck];'
               '[voice][duck]amix=inputs=2:duration=first:normalize=0,alimiter=limit=.89[a]')
    output = root / f'film-{version}.mp4'
    temporary = root / f'film-{version}.{uuid.uuid4().hex}.partial.mp4'
    command = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y',
               '-filter_complex_threads', '2', '-f', 'concat', '-safe', '0', '-i', str(pictures),
               '-f', 'concat', '-safe', '0', '-i', str(subtitle_stream),
               '-i', str(root / 'narration.wav'), '-i', str(root / 'music.wav'),
               '-filter_complex', filters, '-map', '[v]', '-map', '[a]',
               '-c:v', 'h264_videotoolbox', '-b:v', '8M' if width >= 1080 else '1500k',
               '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k',
               '-frames:v', str(total_frames), '-t', str(total_frames/fps),
               '-movflags', '+faststart', '-progress', 'pipe:1', '-nostats', str(temporary)]
    (cache / 'command.json').write_text(json.dumps(command, ensure_ascii=False, indent=2))
    process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
    last_report = -30
    for line in process.stdout:
        if line.startswith('out_time_us='):
            value = line.strip().split('=')[1]
            if value.isdigit():
                elapsed = int(value) / 1e6
                if elapsed-last_report >= 30:
                    print(f'Native {version}: {elapsed:.0f}/{total_frames/fps:.0f}s', flush=True)
                    last_report = elapsed
    if process.wait():
        raise RuntimeError('Native FFmpeg render failed')
    temporary.replace(output)
    report = {'version': version, 'file': str(output), 'size': [width, height],
              'duration': total_frames/fps, 'frames': total_frames, 'scenes': len(timeline),
              'visual_shots': len(shots), 'image_count': len({s['asset'] for s in shots}),
              'caption_count': len(captions), 'renderer': 'FFmpeg native filters / Apple VideoToolbox',
              'camera': 'continuous 24-second sinusoidal 1.015-1.065 zoom; focus 0.5,0.4',
              'transitions': 'straight cuts; global fade in/out',
              'wall_seconds': time.monotonic()-started}
    (root / f'render-{version}.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return output
