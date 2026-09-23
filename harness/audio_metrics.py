"""Deterministic audio metering, explicitly separate from perceptual listening."""
import json
from pathlib import Path
import re

from harness import process


def measure(video, directory, tick=lambda: None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    process.run(['ffmpeg', '-hide_banner', '-nostats', '-i', video, '-vn', '-af',
                 'loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json', '-f', 'null', '-'],
                directory, tick, name='audio-meter')
    text = (directory / 'audio-meter.stderr').read_text()
    matches = re.findall(r'\{\s*"input_i".*?\}', text, re.DOTALL)
    if len(matches) != 1:
        raise ValueError('No unique loudness measurement')
    value = json.loads(matches[0])
    integrated, peak = float(value['input_i']), float(value['input_tp'])
    errors = []
    if not -25 <= integrated <= -9:
        errors.append('Integrated loudness outside -25 to -9 LUFS')
    if peak > -.3:
        errors.append('Insufficient true-peak headroom')
    return {'status': 'failed' if errors else 'passed', 'integrated_lufs': integrated, 'true_peak_dbfs': peak,
            'errors': errors, 'perceptual_listening': 'not_performed'}
