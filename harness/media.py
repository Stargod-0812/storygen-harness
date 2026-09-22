"""Validate and compile explicit per-shot camera and subtitle plans."""
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from harness import process
from harness.store import canonical, digest

FONT = '/System/Library/Fonts/STHeiti Medium.ttc'


def normalize(text):
    """Ignore punctuation/spacing, retaining negation and all numbers."""
    return ''.join(c for _, c in normalization_positions(text))


def normalization_positions(text):
    symbols = {'.', '/', ':', '-', '+', '%', '−'}
    return [(index, c) for index, c in enumerate(text) if c.isalnum() or
            (c in symbols and ((index > 0 and text[index-1].isdigit()) or
                               (index+1 < len(text) and text[index+1].isdigit())))]


def probe(path, directory, tick=lambda: None):
    return json.loads(process.run(['ffprobe', '-v', 'error', '-show_format', '-show_streams', '-of', 'json', path],
                                  directory, tick, name='probe'))


def validate(plan):
    """Reject unsupported camera behavior and uncovered or overlapping frames."""
    if set(plan) - {'title', 'width', 'height', 'fps', 'frames', 'shots', 'captions', 'narration', 'audio', 'music', 'state_contract'}:
        raise ValueError('Unsupported render plan field')
    if 'state_contract' in plan:
        from harness import story_state
        story_state.validate(plan)
    width, height, fps, frames = (plan[k] for k in ('width', 'height', 'fps', 'frames'))
    if (width, height) not in {(1080, 1920), (540, 960)} or fps != 30 or frames < 1:
        raise ValueError('Unsupported output format')
    last = 0
    ids = set()
    for shot in plan['shots']:
        if set(shot) - {'id', 'path', 'start', 'end', 'camera', 'expectation'}:
            raise ValueError('Unsupported shot field')
        if shot['id'] in ids or shot['start'] != last or shot['end'] <= last:
            raise ValueError('Shot identity or frame coverage error')
        ids.add(shot['id'])
        last = shot['end']
        camera = shot['camera']
        if set(camera) - {'zoom', 'focus', 'clock'}:
            raise ValueError('Unsupported camera field')
        if len(camera['zoom']) != 2 or not all(1 <= v <= 1.5 for v in camera['zoom']):
            raise ValueError('Invalid zoom')
        if len(camera['focus']) != 2 or not all(0 <= v <= 1 for v in camera['focus']):
            raise ValueError('Invalid focus')
        if camera.get('clock'):
            clock = camera['clock']
            if set(clock) - {'center', 'radius', 'seconds', 'rate', 'stop_after', 'second_hand'}:
                raise ValueError('Unsupported clock field')
            if len(clock['center']) != 2 or clock['radius'] <= 0 or not math.isfinite(clock['seconds']):
                raise ValueError('Invalid clock')
    if last != frames:
        raise ValueError('Shots do not cover duration')
    previous = 0
    for caption in plan['captions']:
        if not previous <= caption['start'] < caption['end'] <= frames:
            raise ValueError('Invalid caption coverage/order')
        previous = caption['end']
    if normalize(''.join(c['text'] for c in plan['captions'])) != normalize(plan['narration']):
        raise ValueError('Caption text differs from narration')


def subtitle(text, size):
    width, height = size
    scale = width / 1080
    font = ImageFont.truetype(FONT, round(49 * scale))
    rows, row = [], ''
    for char in text:
        if font.getlength(row + char) > width * .84:
            rows.append(row)
            row = char
        else:
            row += char
    if row:
        rows.append(row)
    if len(rows) == 2:
        choices = [(abs(font.getlength(text[:i]) - font.getlength(text[i:])), i)
                   for i in range(1, len(text))
                   if max(font.getlength(text[:i]), font.getlength(text[i:])) <= width * .84
                   and text[i:].lstrip()[:1] not in '，。！？：；、）》】』」”’,.:;!?)]}'
                   and text[:i].rstrip()[-1:] not in '（《【『「“‘([{' ]
        if choices:
            _, split = min(choices)
            rows = [text[:split], text[split:]]
        else:
            raise ValueError('No safe Chinese subtitle line break: ' + text)
    if len(rows) > 2:
        raise ValueError('Subtitle exceeds two safe lines: ' + text)
    layer = Image.new('RGBA', size)
    draw = ImageDraw.Draw(layer)
    if rows:
        for y in range(round(height * .73), height):
            alpha = round(155 * ((y / height - .73) / .27))
            draw.line((0, y, width, y), fill=(4, 8, 12, alpha))
        top = round(1640 * scale) - (len(rows) - 1) * round(31 * scale)
        for index, line in enumerate(rows):
            draw.text((width / 2, top + index * round(66 * scale)), line, font=font, anchor='mt',
                      fill='white', stroke_width=max(1, round(2 * scale)), stroke_fill='#19222c')
    return layer


def render(plan, directory, tick=lambda: None):
    """Render into a new attempt directory; never replace a released filename."""
    validate(plan)
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    pictures = []
    for shot in plan['shots']:
        # CAS files have no suffix; CoreImage cannot reliably infer their format.
        path = directory / ('image-' + digest(shot['path']) + '.png')
        if not path.exists():
            with Image.open(shot['path']) as image:
                image.convert('RGB').save(path)
        pictures.append({'path': str(path), 'startFrame': shot['start'], 'endFrame': shot['end'], 'camera': shot['camera']})
    boundaries = sorted({0, plan['frames'], min(plan['frames'], 90)} | {c[k] for c in plan['captions'] for k in ('start', 'end')})
    captions = []
    for start, end in zip(boundaries, boundaries[1:]):
        text = next((c['text'] for c in plan['captions'] if c['start'] <= start < c['end']), '')
        title = plan['title'] if start < 90 else ''
        sha = hashlib.sha256((text + title).encode()).hexdigest()[:20]
        path = directory / ('caption-' + sha + '.png')
        if not path.exists():
            layer = subtitle(text, (plan['width'], plan['height']))
            if title:
                draw = ImageDraw.Draw(layer)
                font = ImageFont.truetype(FONT, round(plan['width'] * .057))
                if font.getlength(title) > plan['width'] * .88:
                    raise ValueError('Title exceeds safe width')
                draw.text((plan['width'] / 2, plan['height'] * .13), title, font=font, anchor='mt',
                          fill='#fff2d5', stroke_width=2, stroke_fill='#19222c')
            layer.save(path)
        captions.append({'path': str(path), 'endFrame': end})
    job = {k: plan[k] for k in ('width', 'height', 'fps', 'frames')}
    job.update(pictures=pictures, captions=captions)
    job_path = directory / 'render-job.json'
    job_path.write_text(canonical(job))
    swift = Path(__file__).with_name('render.swift')
    binary = directory / 'metal-render'
    process.run(['swiftc', '-O', swift, '-o', binary], directory, tick, name='compile-metal')
    silent = directory / 'silent.mp4'
    process.run([binary, job_path, silent], directory, tick, name='metal-render', timeout=2400)
    output = directory / 'candidate.mp4'
    args = ['ffmpeg', '-v', 'error', '-xerror', '-n', '-i', silent, '-i', plan['audio']]
    if plan.get('music'):
        args += ['-i', plan['music'], '-filter_complex',
                 '[1:a]apad,asplit=2[voice][side];[2:a][side]sidechaincompress=threshold=0.02:ratio=8:attack=10:release=250[bed];[voice][bed]amix=inputs=2:normalize=0,alimiter=limit=0.89[out]', '-map', '0:v', '-map', '[out]']
    else:
        args += ['-map', '0:v', '-map', '1:a', '-af', 'apad,alimiter=limit=0.89']
    args += ['-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-t', str(plan['frames'] / plan['fps']), '-movflags', '+faststart', output]
    process.run(args, directory, tick, name='mux')
    return output


def observations(plan):
    """Observe every subtitle page, shot and both sides of each cut."""
    frames = {}
    for shot in plan['shots']:
        for label, frame in [('start', shot['start']), ('middle', (shot['start'] + shot['end'] - 1) // 2), ('end', shot['end'] - 1)]:
            frames[f"{shot['id']}:{label}"] = frame
    for index, caption in enumerate(plan['captions']):
        frames[f'caption-{index:04}'] = (caption['start'] + caption['end'] - 1) // 2
    if 'state_contract' in plan:
        from harness import story_state
        frames.update({ident: frame for ident, (_, frame) in story_state.probe_frames(plan).items()})
    return frames


def selection_expression(frames):
    """Use a balanced expression to avoid FFmpeg's recursive parser depth limit."""
    terms = [f'eq(n,{frame})' for frame in frames]
    if not terms:
        raise ValueError('No sample frames')
    while len(terms) > 1:
        terms = ['(' + '+'.join(terms[i:i+2]) + ')' for i in range(0, len(terms), 2)]
    return terms[0]


def technical(video, plan, directory, tick=lambda: None):
    validate(plan)
    metadata = probe(video, directory, tick)
    v = next(s for s in metadata['streams'] if s['codec_type'] == 'video')
    a = next(s for s in metadata['streams'] if s['codec_type'] == 'audio')
    errors = []
    if (v['width'], v['height'], v['codec_name'], a['codec_name']) != (plan['width'], plan['height'], 'h264', 'aac'):
        errors.append('Unexpected dimensions/codecs')
    if (int(v['nb_frames']) != plan['frames'] or Fraction(v['avg_frame_rate']) != plan['fps'] or
            abs(float(v['duration']) - plan['frames'] / plan['fps']) > 1 / plan['fps'] or
            abs(float(a['duration']) - float(v['duration'])) > .1):
        errors.append('Duration/frame mismatch')
    frames = observations(plan)
    selected = sorted(set(frames.values()))
    expression = selection_expression(selected)
    directory = Path(directory)
    process.run(['ffmpeg', '-v', 'error', '-xerror', '-n', '-hwaccel', 'videotoolbox', '-i', video,
                 '-map', '0:v', '-vf', f"select='{expression}'", '-fps_mode', 'vfr',
                 '-start_number', '0', directory / 'frame-%05d.jpg', '-map', '0:a', '-f', 'null', '-'],
                directory, tick, name='full-decode', timeout=2400)
    if len(list(directory.glob('frame-*.jpg'))) != len(selected):
        errors.append('Missing frame observations')
    return {'status': 'failed' if errors else 'passed', 'errors': errors, 'full_decode': True,
            'coverage': list(frames), 'samples': {key: str(directory / f'frame-{selected.index(frame):05d}.jpg') for key, frame in frames.items()},
            'frames': plan['frames'], 'dimensions': [v['width'], v['height']]}


def caption_words(text, words, offset, frames):
    """Map real provider word times back to exact approved punctuation/spelling."""
    positions = normalization_positions(text)
    if normalize(''.join(word['text'] for word in words)) != normalize(text):
        raise ValueError('Provider word text cannot be mapped to approved narration')
    output, page, begin, normalized_offset, source_offset = [], '', None, 0, 0
    for index, word in enumerate(words):
        normalized_offset += len(normalize(word['text']))
        end_source = positions[normalized_offset][0] if normalized_offset < len(positions) else len(text)
        page += text[source_offset:end_source]
        source_offset = end_source
        if begin is None:
            begin = round(word['start'] * 30) + offset
        if ((len(page) >= 12 and page.rstrip().endswith(tuple('，。！？；：'))) or
                len(page) >= 24 or index == len(words)-1):
            output.append({'start': begin, 'end': min(offset + frames, round(word['end'] * 30) + offset), 'text': page.strip()})
            page, begin = '', None
    if normalize(''.join(c['text'] for c in output)) != normalize(text):
        raise ValueError('Caption mapping lost text')
    return output


def read_srt(path):
    def seconds(stamp):
        h, m, s = stamp.replace(',', '.').split(':')
        return int(h) * 3600 + int(m) * 60 + float(s)
    result = []
    for block in Path(path).read_text().strip().split('\n\n'):
        lines = block.splitlines()
        start, end = lines[1].split(' --> ')
        result.append({'start': seconds(start), 'end': seconds(end), 'text': ''.join(lines[2:])})
    return result
