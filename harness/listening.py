"""Executable admission tests for a future perceptual-audio adapter.

This module does NOT enable any production listener. A transcript, loudness
measurement, or a model card cannot satisfy the listening release requirement.
An operator-supplied command is tested on actual, independently labelled audio;
labels and expected answers are never sent to that command.
"""
import argparse
import collections
import json
from pathlib import Path
import time
import uuid
import wave

from harness import process
from harness.store import canonical, digest

CATEGORIES = {'clean', 'silence', 'noise', 'clipping', 'masked_speech', 'truncated_speech'}


def unavailable():
    return {'status': 'not_run', 'reason': 'No independently qualified perceptual audio adapter is configured',
            'documentation_supported': 'not_sufficient', 'adapter_implemented': False,
            'real_audio_probe_passed': False, 'asr_or_metering_substitute': False}


def validate_answer(answer, duration):
    if not isinstance(answer, dict) or set(answer) != {'quality', 'heard_description', 'issues'}:
        raise ValueError('Malformed/empty listening response')
    if answer['quality'] not in {'usable', 'unusable', 'uncertain'}:
        raise ValueError('Invalid perceptual quality')
    text = answer['heard_description']
    if not isinstance(text, str) or len(text.strip()) < 4 or len(text) > 6000:
        raise ValueError('Empty or unbounded listening description')
    grams = collections.Counter(text[i:i+12] for i in range(max(0, len(text)-11)))
    if grams and max(grams.values()) >= 8:
        raise ValueError('Repetitive/degenerate listening response')
    for issue in answer['issues']:
        if set(issue) != {'kind', 'start', 'end', 'description'} or issue['kind'] not in CATEGORIES-{'clean'}:
            raise ValueError('Malformed listening evidence')
        if not 0 <= issue['start'] < issue['end'] <= duration + .05 or not issue['description']:
            raise ValueError('Missing/out-of-range audible evidence interval')
    return answer


class CommandAdapter:
    """Explicitly configured local bridge. Not a new API/provider fallback."""

    def __init__(self, config):
        self.config = config
        if (not isinstance(config.get('argv'), list) or not config['argv'] or
                not all(isinstance(x, str) for x in config['argv']) or
                not config.get('id') or not config.get('version')):
            raise ValueError('Adapter requires id, version and argv')
        self.identity = {k: config[k] for k in ('id', 'version', 'argv')}

    def observe(self, audio, directory, timeout):
        request = {'audio_file': str(Path(audio).resolve()),
                   'task': 'Listen to the actual audio. Assess intelligibility, noise, clipping, masking and truncation. '
                           'Return JSON with quality usable/unusable/uncertain, heard_description, and issues '
                           '[{kind,start,end,description}]. No transcript or intended story is supplied. '
                           'Do not claim to hear audio if the adapter cannot decode/send it.'}
        raw = process.run(self.config['argv'], directory, timeout=timeout, stdin=canonical(request), name='listener')
        return json.loads(raw)


def probe(manifest_path, adapter, directory, *, repeats=2, timeout=90):
    """Fail closed on timeout, empty/repeated output, missing categories or bad input.

    The source WAVs must be real labelled audio, not fixture verdicts or a text-only
    prompt masquerading as listening. Success is scoped to this adapter revision
    and suite; it is not overall quality calibration and does not update a Gate.
    """
    if adapter is None:
        return dict(unavailable(), probe_status='not_run', production_enabled=False)
    if repeats < 2 or timeout <= 0:
        raise ValueError('Require repeated bounded real-audio probes')
    manifest_path = Path(manifest_path).resolve()
    manifest = json.loads(manifest_path.read_text())
    cases = manifest['cases']
    if (not manifest.get('independent_labels') or {c['category'] for c in cases} != CATEGORIES or
            len({c['id'] for c in cases}) != len(cases)):
        raise ValueError('Need independently labelled coverage of all perceptual categories')
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if len({c['sha256'] for c in cases}) != len(cases):
        raise ValueError('Repeated audio bytes cannot provide distinct listening probes')
    results = []
    for case in cases:
        audio = (manifest_path.parent/case['path']).resolve()
        if digest(audio) != case['sha256']:
            raise ValueError('Probe audio hash mismatch')
        with wave.open(str(audio), 'rb') as wav:
            duration = wav.getnframes()/wav.getframerate()
            if duration < 1 or wav.getsampwidth() != 2:
                raise ValueError('Use at least one second of PCM16 WAV for each probe')
            parameters, pcm = wav.getparams(), wav.readframes(wav.getnframes())
        # Strip filenames and optional WAV metadata that could reveal the label.
        blind_audio = directory / (uuid.uuid4().hex+'.wav')
        with wave.open(str(blind_audio), 'wb') as blinded:
            blinded.setparams(parameters)
            blinded.writeframes(pcm)
        for repeat in range(repeats):
            started = time.monotonic()
            row = {'case': case['id'], 'repeat': repeat, 'audio_sha256': case['sha256'], 'adapter_input_sha256': digest(blind_audio)}
            try:
                answer = validate_answer(adapter.observe(blind_audio, directory/f'{len(results):04}', timeout), duration)
                kinds = {i['kind'] for i in answer['issues']}
                ok = (answer['quality'] == 'usable' and not kinds) if case['category'] == 'clean' else (
                    answer['quality'] == 'unusable' and case['category'] in kinds)
                row.update(status='passed' if ok else 'failed', answer=answer)
            except Exception as exc:
                row.update(status='failed', reason=type(exc).__name__+': '+str(exc))
            row['seconds'] = round(time.monotonic()-started, 3)
            if row['seconds'] > timeout+5:
                row.update(status='failed', reason='Adapter violated deadline')
            results.append(row)
    success = bool(results) and all(r['status'] == 'passed' for r in results)
    report = {'probe_status': 'passed' if success else 'failed', 'production_enabled': False,
              'adapter': adapter.identity, 'manifest_sha256': digest(manifest_path), 'results': results,
              'scope': 'perceptual capability probe only; not population-level calibration or a production adapter registration'}
    (directory/'probe-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest')
    parser.add_argument('--adapter', help='Explicit local command adapter configuration JSON (no API fallback)')
    parser.add_argument('--output', default='listening-probe')
    parser.add_argument('--timeout', type=float, default=90)
    parser.add_argument('--repeats', type=int, default=2)
    args = parser.parse_args()
    if args.adapter and not args.manifest:
        parser.error('--adapter requires --manifest with independent labels')
    adapter = CommandAdapter(json.loads(Path(args.adapter).read_text())) if args.adapter else None
    report = probe(args.manifest, adapter, args.output, repeats=args.repeats, timeout=args.timeout)
    Path(args.output).mkdir(parents=True, exist_ok=True)
    (Path(args.output)/'probe-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report.get('probe_status') == 'passed' else 2)


if __name__ == '__main__':
    main()
