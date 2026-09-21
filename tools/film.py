"""Compile a source-mapped portrait film from approved images and TTS captions."""
import argparse
import bisect
import hashlib
import html
import json
import math
from pathlib import Path
import re
import subprocess

from PIL import Image, ImageDraw, ImageFont, ImageFilter
from storygen import render as core
from clock_overlay import clock_camera
from render_lock import acquire_version_lock

ROOT = Path(__file__).resolve().parents[1] / 'productions/seventh-stop'
FONT = '/System/Library/Fonts/STHeiti Medium.ttc'


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def norm(text):
    return ''.join(c for c in html.unescape(text) if c.isalnum())


def read_srt(path):
    """Read provider sentence boundaries without calling them ASR results."""
    events = []
    def seconds(stamp):
        h, m, s = stamp.replace(',', '.').split(':')
        return int(h) * 3600 + int(m) * 60 + float(s)
    for block in path.read_text().strip().split('\n\n'):
        lines = block.splitlines()
        begin, end = lines[1].split(' --> ')
        events.append({'text': ''.join(lines[2:]), 'start': seconds(begin),
                       'end': seconds(end)})
    return events


def pages(text, limit=28):
    """Split display pages at punctuation without changing narration content."""
    phrases = re.findall(r'.+?[，。！？；：、]|.+$', text)
    result, current = [], ''
    for phrase in phrases:
        while len(phrase) > limit:
            if current:
                result.append(current)
                current = ''
            result.append(phrase[:limit])
            phrase = phrase[limit:]
        if current and len(current) + len(phrase) > limit:
            result.append(current)
            current = ''
        current += phrase
    if current:
        result.append(current)
    if ''.join(result) != text:
        raise ValueError('Caption paging changed source text')
    return result


class PortraitGraphics(core.Graphics):
    """Portrait typography using independent 1080x1920 design coordinates."""
    def __init__(self, size, font, project):
        self.w, self.h = size
        self.k = self.w / 1080
        self.font, self.project, self.cache = font, project, {}
        self.shade = Image.new('RGBA', size)
        draw = ImageDraw.Draw(self.shade)
        for y in range(self.h):
            position = y / self.h
            opacity = int(125 * max(0, (position - .74) / .26) ** 1.5)
            if opacity:
                draw.line((0, y, self.w, y), fill=(5, 9, 14, opacity))

    def overlay(self, scene, caption, accent, version, only_accent=False):
        key = (caption, accent, only_accent)
        if key in self.cache:
            return self.cache[key]
        layer = Image.new('RGBA', (self.w, self.h))
        draw = ImageDraw.Draw(layer)
        if caption and not only_accent:
            rows, row = [], ''
            font = self.f(49)
            for character in caption:
                if font.getlength(row + character) > self.w * .84:
                    rows.append(row)
                    row = character
                else:
                    row += character
            if row:
                rows.append(row)
            if len(rows) > 2:
                raise ValueError('Portrait caption exceeds two safe lines')
            if len(rows) == 2:
                candidates = []
                for split in range(1, len(caption)):
                    left, right = caption[:split], caption[split:]
                    widths = [font.getlength(left), font.getlength(right)]
                    if max(widths) > self.w * .84 or right[0] in '，。！？；：、”':
                        continue
                    penalty = 0 if left[-1] in '，。！？；：、”' else 65 * self.k
                    candidates.append((abs(widths[0]-widths[1]) + penalty, left, right))
                if candidates:
                    _, left, right = min(candidates)
                    rows = [left, right]
            y = 1640 - 34 * (len(rows) - 1)
            # A feathered local scrim protects captions on bright skin and props.
            scrim = Image.new('RGBA', layer.size)
            sd = ImageDraw.Draw(scrim)
            sd.rounded_rectangle(
                tuple(round(v * self.k) for v in (48, y - 53, 1032, y + 85)),
                radius=round(26 * self.k), fill=(3, 7, 12, 92))
            layer = Image.alpha_composite(layer, scrim.filter(
                ImageFilter.GaussianBlur(17 * self.k)))
            for row in rows:
                self.text(layer, (540, y), row, 49, (250, 247, 239, 255),
                          anchor='mm', stroke=3)
                y += 68
        if accent:
            self.text(layer, (540, 290), accent, 73,
                      (243, 221, 176, 255), anchor='mm', stroke=2)
        self.cache[key] = layer
        return layer


def compile_timeline():
    """Bind source, provider timing and planned pictures to a versioned timeline."""
    source = (ROOT / 'narration.txt').read_text()
    paragraphs = [line.strip() for line in source.splitlines() if line.strip()]
    plan = json.loads((ROOT / 'storyboard-draft.json').read_text())
    events = read_srt(ROOT / 'speech/narration.srt')
    if norm(source) != norm(''.join(item['text'] for item in events)):
        raise ValueError('Provider caption text does not cover narration')
    offset, offsets = 0, []
    for event in events:
        length = len(norm(event['text']))
        offsets.append(offset)
        event.update(char_start=offset, char_end=offset + length)
        offset += length
    def at(char_offset):
        if char_offset >= offset:
            return events[-1]['end']
        event = events[max(0, bisect.bisect_right(offsets, char_offset) - 1)]
        fraction = (char_offset - event['char_start']) / max(
            1, event['char_end'] - event['char_start'])
        return event['start'] + fraction * (event['end'] - event['start'])
    total = core.duration(ROOT / 'narration.wav')
    cursor, timeline, project_scenes = 0, [], []
    for index, (text, planned) in enumerate(zip(paragraphs, plan['scenes'])):
        start = 0 if index == 0 else at(cursor)
        end = at(cursor + len(norm(text)))
        captions, local_chars = [], cursor
        for page in pages(text):
            page_start = at(local_chars)
            local_chars += len(norm(page))
            page_end = at(local_chars)
            captions.append({'text': page, 'start': page_start,
                             'end': page_end,
                             'alignment': 'provider sentence boundaries; intra-sentence text interpolation'})
        names = planned['planned_assets']
        if index == 45:
            names = ['22-clock', '22-clock']
        if index == 46:
            names = ['25-packing']
        if index == 56:
            names = ['29-keepsake']
        beats = []
        for number, name in enumerate(names):
            # Small camera moves preserve headroom and avoid magnifying artifacts.
            zoom = [1.015, 1.065] if (index + number) % 2 == 0 else [1.065, 1.015]
            focus = [.5, .35] if name not in ['01-watch-stop', '19-repair', '20-watch-running', '15-drawer', '06-ticket'] else [.5, .55]
            beats.append({'asset': name, 'fraction': number / len(names),
                          'motion': 'push', 'camera': {'zoom': zoom, 'focus': focus}})
            if name == '29-keepsake':
                beats[-1]['camera']['zoom'] = [1.025, 1.025]
            if name == '20-watch-running':
                clock = {'center': [486, 815], 'radius': 248,
                         'seconds': 17 * 3600 + 12 * 60 + 12, 'rate': 0}
                if index == 1:
                    clock.update(seconds=17 * 3600 + 12 * 60 + 9,
                                 rate=1, stop_after=3)
                elif index >= 35:
                    base = (17 * 3600 + 42 * 60 + 52 if index < 50 else
                            18 * 3600 + 10 * 60)
                    origin = timeline[35]['start'] if index > 35 and index < 50 else start
                    clock.update(seconds=base + start-origin, rate=1)
                beats[-1]['camera']['clock'] = clock
            elif name == '22-clock':
                clock = {'center': [454, 558], 'radius': 150,
                         'seconds': 17 * 3600 + 39 * 60, 'rate': 1,
                         'second_hand': False}
                if index == 26:
                    clock['seconds'] = 17 * 3600 + 41 * 60
                elif index == 39:
                    clock['seconds'] = 17 * 3600 + 43 * 60
                elif index == 45:
                    clock['seconds'] = 17 * 3600 + 55 * 60 if number == 0 else 18 * 3600
                beats[-1]['camera']['clock'] = clock
        if index == 45:
            six_cue = next(c for c in captions if '六点整' in c['text'])
            beats[1]['fraction'] = (six_cue['start']-start) / (end-start)
        scene = {'id': planned['id'], 'lines': [text], 'asset': names[0],
                 'chapter': '', 'motion': 'push', 'layout': 'label',
                 'visual_beats': beats, 'source_paragraph': index}
        if index == 2:
            scene.update(accent='第七次停摆', accent_duration=3.5)
        project_scenes.append(scene)
        timeline.append(dict(scene, start=start, end=end, captions=captions))
        cursor += len(norm(text))
    if len(paragraphs) != len(plan['scenes']) or cursor != offset:
        raise ValueError('Paragraph/source mapping is incomplete')
    for left, right in zip(timeline, timeline[1:]):
        left['end'] = right['start']
    timeline[-1]['end'] = total
    all_captions = [caption for scene in timeline for caption in scene['captions']]
    for caption, following in zip(all_captions, all_captions[1:]):
        caption['end'] = min(caption['end'], following['start'])
    for scene in timeline:
        for caption in scene['captions']:
            caption['start'] = max(caption['start'], scene['start'])
            caption['end'] = min(caption['end'], scene['end'])
            if caption['end'] <= caption['start']:
                raise ValueError('Empty caption duration')
    project = {'title': '第七次停摆', 'width': 1080, 'height': 1920,
               'fps': 30, 'font': FONT, 'scenes': project_scenes,
               'show_chapter': False, 'show_progress': False,
               'transition_seconds': .16, 'render_workers': 3,
               'music_volume': .19}
    (ROOT / 'project.json').write_text(json.dumps(project, ensure_ascii=False, indent=2))
    (ROOT / 'timeline.json').write_text(json.dumps(timeline, ensure_ascii=False, indent=2))
    def stamp(seconds):
        ms = round(seconds * 1000)
        return f'{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02},{ms%1000:03}'
    (ROOT / 'captions.srt').write_text('\n\n'.join(
        f'{i+1}\n{stamp(c["start"])} --> {stamp(c["end"])}\n{c["text"]}'
        for i, c in enumerate(all_captions)), encoding='utf-8')
    return project, timeline


def approved_assets(project):
    """Reject unreviewed or changed assets before rendering."""
    names = {b['asset'] for scene in project['scenes'] for b in scene['visual_beats']}
    records = {}
    for name in sorted(names):
        path = ROOT / 'assets' / f'{name}.png'
        meta = json.loads(path.with_suffix('.json').read_text())
        if meta['review_status'] != 'approved' or digest(path) != meta['sha256']:
            raise ValueError('Image is unreviewed or changed: ' + name)
        records[name] = meta['sha256']
    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['compile', 'render'])
    parser.add_argument('--width', type=int, default=1080)
    parser.add_argument('--version', default='final')
    parser.add_argument('--renderer', choices=['native', 'pillow'], default='native')
    args = parser.parse_args()
    project, timeline = compile_timeline()
    if args.command == 'compile':
        print(json.dumps({'seconds': timeline[-1]['end'],
                          'paragraphs': len(timeline),
                          'captions': sum(len(s['captions']) for s in timeline)}))
        return
    render_guard = acquire_version_lock(ROOT, args.version)
    hashes = approved_assets(project)
    folder = ROOT / 'versions' / args.version
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {'source_sha256': digest(ROOT / 'narration.txt'),
                'audio_sha256': digest(ROOT / 'narration.wav'),
                'music_sha256': digest(ROOT / 'music.wav'),
                'assets': hashes, 'project': project, 'timeline': timeline,
                'width': args.width, 'image_provider': 'built-in image_gen',
                'image_model': 'not exposed by tool', 'renderer': args.renderer,
                'code_sha256': {name: digest(Path(__file__).parent / name)
                                for name in ['film.py', 'native_render.py', 'clock_overlay.py']}}
    (folder / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    if args.renderer == 'native':
        import native_render
        video = native_render.render(project, ROOT, timeline, args.width,
                                     args.version, PortraitGraphics)
    else:
        core.Graphics = PortraitGraphics
        core.camera = clock_camera(core.camera)
        video = core.render(project, ROOT, timeline=timeline, width=args.width,
                            version=args.version, music=ROOT / 'music.wav')
    report_path = ROOT / f'render-{args.version}.json'
    report = json.loads(report_path.read_text())
    report.update(provider='built-in image_gen', model='not exposed by tool',
                  tts='Edge TTS / zh-CN-YunxiNeural / +8%',
                  manifest=str(folder / 'manifest.json'), sha256=digest(video))
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(video)


if __name__ == '__main__':
    main()
