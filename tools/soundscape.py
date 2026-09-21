"""Create a deterministic sparse score and quiet rain/clock accents."""
import json
import math
from pathlib import Path
import wave

import numpy as np

ROOT = Path(__file__).resolve().parents[1] / 'productions/seventh-stop'
RATE = 24000


def main():
    timeline = json.loads((ROOT / 'timeline.json').read_text())
    duration = timeline[-1]['end']
    count = math.ceil(duration * RATE)
    mix = np.zeros((count, 2), dtype=np.float32)
    rng = np.random.default_rng(7107)
    resolution = timeline[50]['start']

    def note(start, length, midi, gain, pan=0):
        begin = round(start * RATE)
        length = min(round(length * RATE), count - begin)
        if length <= 0:
            return
        t = np.arange(length, dtype=np.float32) / RATE
        hz = 440 * 2 ** ((midi - 69) / 12)
        tone = (np.sin(2 * np.pi * hz * t)
                + .21 * np.sin(2 * np.pi * hz * 2.004 * t)
                + .06 * np.sin(2 * np.pi * hz * 3.011 * t))
        envelope = np.minimum(1, t / .035) * np.exp(-t / 2.3)
        envelope *= np.minimum(1, (length / RATE - t) / .25)
        value = gain * tone * envelope
        mix[begin:begin + length, 0] += value * math.sqrt((1 - pan) / 2)
        mix[begin:begin + length, 1] += value * math.sqrt((1 + pan) / 2)

    chords = [[50, 57, 65, 69], [46, 53, 62, 65],
              [48, 55, 64, 67], [45, 52, 61, 64]]
    for index, start in enumerate(np.arange(1, duration, 8.5)):
        chord = chords[index % len(chords)]
        if start > resolution:
            chord = [[50, 57, 66, 69], [55, 62, 66, 71],
                     [47, 54, 62, 66], [45, 52, 61, 64]][index % 4]
        for position, midi in enumerate(chord):
            note(float(start + position * .8), 7.5, midi,
                 .085 if position == 0 else .050, (position - 1.5) / 5)
    # Rain has no sharp high-frequency hiss that competes with consonants.
    noise = rng.standard_normal(count).astype(np.float32)
    rain = (noise + np.roll(noise, 1) + np.roll(noise, 2)) * .008
    mix[:, 0] += rain
    mix[:, 1] += np.roll(rain, 67)

    def click(time, gain=.22, length=.065, pitch=2400):
        begin = round(time * RATE)
        size = min(round(length * RATE), count - begin)
        if size <= 0:
            return
        t = np.arange(size, dtype=np.float32) / RATE
        sound = (np.sin(2 * np.pi * pitch * t)
                 + .35 * rng.standard_normal(size))
        sound *= gain * np.exp(-t * 95)
        mix[begin:begin + size] += sound[:, None]

    for n in range(3):
        click(timeline[1]['start'] + .35 + n * .45, .28)
    for start in np.arange(timeline[35]['start'], timeline[38]['start'], .4):
        click(float(start), .17, pitch=3100)
    shutter = timeline[55]['start'] + .15
    click(shutter, .55, .12, 1600)
    click(shutter + .075, .35, .09, 1050)
    fade = np.minimum(1, np.arange(count) / (RATE * 2))
    fade *= np.minimum(1, np.arange(count)[::-1] / (RATE * 3))
    mix *= fade[:, None]
    peak = float(np.abs(mix).max())
    if peak > .8:
        mix *= .8 / peak
    with wave.open(str(ROOT / 'music.wav'), 'wb') as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes((np.clip(mix, -1, 1) * 32767).astype('<i2').tobytes())
    (ROOT / 'music.json').write_text(json.dumps({
        'source': 'original procedural sparse harmonic score and synthetic rain/clock/shutter',
        'sample_rate': RATE, 'duration': duration, 'seed': 7107,
        'resolution_at': resolution, 'shutter_at': shutter,
        'audio_listening': 'not_performed',
    }, indent=2))
    print('Soundscape:', duration, 'seconds')


if __name__ == '__main__':
    main()
