"""Independent decoded-frame conformance for the supported still-image renderer.

This measures executed camera transforms. It is not a claim of human playback
or general-purpose temporal scene understanding.
"""
import math

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance

from harness import media


def expected_frame(plan, shot, frame):
    with Image.open(shot['path']) as opened:
        image = opened.convert('RGB')
    camera = shot['camera']
    elapsed = (frame - shot['start']) / plan['fps']
    clock = camera.get('clock')
    if clock:
        time = min(elapsed, clock.get('stop_after', float('inf')))
        seconds = clock['seconds'] + math.floor(time * 4) / 4 * clock.get('rate', 1)
        draw = ImageDraw.Draw(image)
        cx, cy = clock['center']
        radius = clock['radius']
        hands = [(seconds/43200*2*math.pi, .58, .05), (seconds/3600*2*math.pi, .83, .035)]
        if clock.get('second_hand', True):
            hands.append((seconds/60*2*math.pi, .89, 2/radius))
        for angle, length, width in hands:
            draw.line((cx, cy, cx+math.sin(angle)*radius*length, cy-math.cos(angle)*radius*length),
                      fill=(31, 28, 26), width=max(1, round(radius*width)))
    progress = (frame - shot['start']) / max(1, shot['end'] - shot['start'] - 1)
    eased = progress * progress * (3 - 2 * progress)
    zoom = camera['zoom'][0] + (camera['zoom'][1] - camera['zoom'][0]) * eased
    width, height = plan['width'], plan['height']
    scale = max(width/image.width, height/image.height) * zoom
    left = (image.width*scale-width)*camera['focus'][0]
    top = (image.height*scale-height)*camera['focus'][1]
    result = image.transform((width, height), Image.Transform.AFFINE,
                             (1/scale, 0, left/scale, 0, 1/scale, top/scale), Image.Resampling.BICUBIC)
    t, duration = frame/plan['fps'], plan['frames']/plan['fps']
    fade = max(0, min(1, t/.4, (duration-t)/.6))
    return ImageEnhance.Brightness(result).enhance(fade)


def verify(plan, samples):
    frame_map = media.observations(plan)
    measured = []
    for ident, frame in frame_map.items():
        shot = next(s for s in plan['shots'] if s['start'] <= frame < s['end'])
        expected = expected_frame(plan, shot, frame).resize((270, 480))
        with Image.open(samples[ident]) as image:
            actual = image.convert('RGB').resize((270, 480))
        # Ignore typography while comparing independent camera/clock rendering.
        a = np.asarray(actual, dtype=np.float32)[105:335, 15:255]
        b = np.asarray(expected, dtype=np.float32)[105:335, 15:255]
        error = float(np.abs(a-b).mean())
        measured.append({'id': ident, 'frame': frame, 'mean_absolute_rgb_error': round(error, 3)})
    failed = [v for v in measured if v['mean_absolute_rgb_error'] > 8]
    clock_shots = [s['id'] for s in plan['shots'] if s['camera'].get('clock')]
    return {'status': 'failed' if failed else ('uncertain' if clock_shots else 'passed'),
            'clock_validation': {'status': 'uncertain' if clock_shots else 'not_applicable',
                                 'shots': clock_shots, 'reason': 'Global pixel error cannot certify small clock hands'}, 'coverage': list(frame_map),
            'method': 'independent_Pillow_affine_vs_actual_decoded_Metal_frames',
            'threshold_rgb_levels': 8, 'measurements': measured, 'failures': failed,
            'human_playback': 'not_performed', 'scope': 'camera_transform_conformance_at_required_samples_clock_not_certified'}
