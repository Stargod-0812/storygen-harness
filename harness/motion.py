"""Independent decoded-frame conformance for the supported still-image renderer.

This measures executed camera transforms. It is not a claim of human playback
or general-purpose temporal scene understanding.
"""
import math

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance

from harness import media


def expected_frame(plan, shot, frame, *, fade=True):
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
    factor = max(0, min(1, t/.4, (duration-t)/.6)) if fade else 1
    return ImageEnhance.Brightness(result).enhance(factor)


def verify(plan, samples):
    frame_map = media.observations(plan)
    measured, details = [], []
    for ident, frame in frame_map.items():
        shot = next(s for s in plan['shots'] if s['start'] <= frame < s['end'])
        if shot['camera'].get('clock'):
            details.append(dict(clock_detail(plan, shot, frame, samples[ident]), id=ident, frame=frame))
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
    clock_failures = [d for d in details if d['status'] == 'failed']
    return {'status': 'failed' if failed or clock_failures else ('uncertain' if clock_shots else 'passed'),
            'clock_validation': {'status': 'failed' if clock_failures else ('uncertain' if clock_shots else 'not_applicable'),
                                 'local_observations': details,
                                 'shots': clock_shots, 'reason': 'Global pixel error cannot certify small clock hands'}, 'coverage': list(frame_map),
            'method': 'independent_Pillow_affine_vs_actual_decoded_Metal_frames',
            'threshold_rgb_levels': 8, 'measurements': measured, 'failures': failed,
            'human_playback': 'not_performed', 'scope': 'camera_transform_conformance_at_required_samples_clock_not_certified'}


def clock_detail(plan, shot, frame, sample):
    """Localized negative check. Never certify clock time from global RGB means.

    Compare expected hand pixels against the no-overlay plate at native output
    resolution. A missing overlay can fail deterministically; agreement remains
    uncertain until semantic time/cue and renderer-specific tolerance are verified.
    """
    import copy
    clock = shot['camera'].get('clock')
    if not clock:
        return {'status': 'not_applicable'}
    with Image.open(sample) as opened:
        actual = opened.convert('RGB')
    if actual.size != (plan['width'], plan['height']):
        return {'status': 'uncertain', 'reason': 'Not a native-resolution decoded sample'}
    with Image.open(shot['path']) as original:
        progress = (frame-shot['start'])/max(1, shot['end']-shot['start']-1)
        eased = progress*progress*(3-2*progress)
        zoom = shot['camera']['zoom'][0]+(shot['camera']['zoom'][1]-shot['camera']['zoom'][0])*eased
        diameter = 2*clock['radius']*max(plan['width']/original.width, plan['height']/original.height)*zoom
    if diameter < 64:
        return {'status': 'uncertain', 'reason': 'Clock region below 64 native pixels', 'diameter_pixels': diameter}
    no_clock = copy.deepcopy(shot)
    no_clock['camera'].pop('clock')
    expected = np.asarray(expected_frame(plan, shot, frame), dtype=np.float32)
    base = np.asarray(expected_frame(plan, no_clock, frame), dtype=np.float32)
    observed = np.asarray(actual, dtype=np.float32)
    mask = np.abs(expected-base).max(axis=2) > 25
    points = np.argwhere(mask)
    if len(points) < 24:
        return {'status': 'uncertain', 'reason': 'Hand mask unresolved/occluded/faded; no inference from mean RGB'}
    y0, x0 = points.min(axis=0)
    y1, x1 = points.max(axis=0)+1
    against_expected = float(np.abs(observed[mask]-expected[mask]).mean())
    against_plate = float(np.abs(observed[mask]-base[mask]).mean())
    missing = against_plate < 6 and against_expected > 25
    return {'status': 'failed' if missing else 'uncertain',
            'reason': 'Missing expected clock overlay in local hand mask' if missing else
                      'Local overlay evidence only; exact clock time and audio cue remain unverified',
            'roi': [int(x0), int(y0), int(x1), int(y1)], 'native_pixels': int(len(points)),
            'masked_error_expected': round(against_expected, 3), 'masked_error_no_hands': round(against_plate, 3),
            'thresholds': {'min_hand_pixels': 24, 'missing_error_expected_gt': 25, 'missing_error_plate_lt': 6},
            'tolerance_calibrated_on_Metal': False}
