"""Listening adapter wiring and anti-AI-tone planning checks."""
import json
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from harness import judgments, listening, process


def write_tone(path, amplitude=8000, seconds=1.0, rate=16000):
    path = Path(path)
    frames = int(rate * seconds)
    with wave.open(str(path), 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(int(amplitude).to_bytes(2, 'little', signed=True) * frames)
    return path


def linux_run(args, directory, tick=lambda: None, timeout=1200, stdin=None, name='command'):
    """subprocess stand-in for process.run where macOS kqueue is unavailable."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        list(map(str, args)), input=None if stdin is None else stdin.encode(),
        capture_output=True, timeout=timeout, check=False)
    (directory / f'{name}.stdout').write_bytes(completed.stdout)
    (directory / f'{name}.stderr').write_bytes(completed.stderr)
    if completed.returncode:
        raise RuntimeError(f'{name} exited {completed.returncode}; inspect {directory / (name + ".stderr")}')
    return completed.stdout.decode(errors='replace')


class FakeAdapter:
    identity = {'id': 'fake', 'version': '1', 'argv': ['fake']}

    def __init__(self, answer):
        self.answer = answer

    def observe(self, audio, directory, timeout):
        return dict(self.answer)


class ListeningAdapterTests(unittest.TestCase):
    def test_unavailable_without_adapter(self):
        report = listening.unavailable()
        self.assertEqual(report['status'], 'not_run')
        self.assertFalse(report['adapter_implemented'])

    def test_review_passes_with_configured_adapter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = write_tone(root / 'mix.wav')
            adapter = FakeAdapter({'quality': 'usable',
                                   'heard_description': '测试：声音清楚。',
                                   'issues': []})
            with mock.patch.object(listening, 'extract_audio', return_value=audio):
                report = listening.review(root / 'unused.mp4', adapter, root / 'out')
            self.assertEqual(report['status'], 'passed', report)
            self.assertEqual(report['adapter']['id'], 'fake')
            self.assertFalse(report['asr_or_metering_substitute'])

    def test_review_fails_when_adapter_marks_unusable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = write_tone(root / 'mix.wav', amplitude=0)
            adapter = FakeAdapter({
                'quality': 'unusable',
                'heard_description': '几乎无声',
                'issues': [{'kind': 'silence', 'start': 0, 'end': 0.5, 'description': 'near silence'}],
            })
            with mock.patch.object(listening, 'extract_audio', return_value=audio):
                report = listening.review(root / 'unused.mp4', adapter, root / 'out')
            self.assertEqual(report['status'], 'failed', report)

    def test_fixture_argv_reports_usable_on_energy(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio = write_tone(Path(tmp) / 'a.wav')
            request = json.dumps({'audio_file': str(audio), 'task': 'listen'})
            completed = subprocess.run(
                [sys.executable, '-m', 'harness.listening', 'fixture'],
                input=request.encode(), capture_output=True, check=True)
            answer = json.loads(completed.stdout.decode())
            self.assertEqual(answer['quality'], 'usable')
            listening.validate_answer(answer, 1.0)

    def test_fixture_argv_reports_unusable_on_silence(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio = write_tone(Path(tmp) / 'a.wav', amplitude=0)
            request = json.dumps({'audio_file': str(audio), 'task': 'listen'})
            completed = subprocess.run(
                [sys.executable, '-m', 'harness.listening', 'fixture'],
                input=request.encode(), capture_output=True, check=True)
            answer = json.loads(completed.stdout.decode())
            self.assertEqual(answer['quality'], 'unusable')

    def test_command_adapter_via_linux_run_shim(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = write_tone(root / 'a.wav')
            adapter = listening.CommandAdapter({
                'id': 'fixture-listener', 'version': 'test-1',
                'argv': [sys.executable, '-m', 'harness.listening', 'fixture'],
            })
            with mock.patch.object(process, 'run', linux_run):
                answer = listening.validate_answer(adapter.observe(audio, root / 'obs', 30), 1.0)
            self.assertEqual(answer['quality'], 'usable')

    def test_pipeline_uses_configured_adapter(self):
        from harness.pipeline import Pipeline
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = write_tone(root / 'mix.wav')
            pipe = Pipeline.__new__(Pipeline)
            pipe.spec = {'listening_adapter': {
                'id': 'fixture-listener', 'version': 'test-1',
                'argv': [sys.executable, '-m', 'harness.listening', 'fixture'],
            }}
            pipe.directory = root
            pipe.tick = lambda: None
            with mock.patch.object(listening, 'extract_audio', return_value=audio), \
                    mock.patch.object(process, 'run', linux_run):
                report = pipe.listening_review(str(root / 'unused.mp4'), 0)
            self.assertEqual(report['status'], 'passed', report)

    def test_pipeline_without_adapter_stays_unavailable(self):
        from harness.pipeline import Pipeline
        pipe = Pipeline.__new__(Pipeline)
        pipe.spec = {}
        report = pipe.listening_review('unused.mp4', 0)
        self.assertEqual(report['status'], 'not_run')
        self.assertFalse(report['adapter_implemented'])


class AiToneJudgmentTests(unittest.TestCase):
    def base_plan(self, **overrides):
        plan = {
            'title': '灯下',
            'style': '竖版叙事插画，雨夜冷光',
            'characters': [{'id': 'sister', 'description': '年轻女人，黑色短发，驼色大衣'}],
            'facts': [{'id': 'umbrella', 'entity': '红伞', 'values': ['open', 'closed']}],
            'shots': [
                {'text': '雨夜的车站只剩一盏灯，姐姐握着合拢的红伞，一直在灯下等弟弟回来。',
                 'visual_prompt': '雨夜车站，姐姐独等，伞合拢',
                 'expectation': '姐姐独等，伞合拢', 'characters': ['sister'],
                 'camera': {'zoom': [1.0, 1.05], 'focus': [.5, .4]},
                 'constraints': [{'fact': 'umbrella', 'allowed': ['closed'], 'presence': 'required',
                                  'precision': 'coarse', 'anchor': '握着合拢的红伞'}]},
                {'text': '弟弟终于跑到灯下，姐姐撑开红伞，两个人一起慢慢走回了家。',
                 'visual_prompt': '弟弟到灯下，伞撑开罩两人',
                 'expectation': '伞已撑开罩两人', 'characters': ['sister'],
                 'camera': {'zoom': [1.05, 1.0], 'focus': [.5, .35]},
                 'constraints': [{'fact': 'umbrella', 'allowed': ['open'], 'presence': 'required',
                                  'precision': 'coarse', 'anchor': '姐姐撑开红伞'}]},
            ],
        }
        plan.update(overrides)
        return plan

    def test_short_chinese_visual_prompt_accepted(self):
        narration = ('雨夜的车站只剩一盏灯，姐姐握着合拢的红伞，一直在灯下等弟弟回来。'
                     '弟弟终于跑到灯下，姐姐撑开红伞，两个人一起慢慢走回了家。')
        judgments.story_plan(self.base_plan(), {'narration': narration})

    def test_cinematic_filler_rejected(self):
        narration = ('雨夜的车站只剩一盏灯，姐姐握着合拢的红伞，一直在灯下等弟弟回来。'
                     '弟弟终于跑到灯下，姐姐撑开红伞，两个人一起慢慢走回了家。')
        plan = self.base_plan(style='电影感叙事插画，油画质感的雨夜光线')
        with self.assertRaisesRegex(ValueError, '电影感|油画质感|filler'):
            judgments.story_plan(plan, {'narration': narration})

    def test_creative_guidance_rejects_revenge_as_default(self):
        from harness import creative
        self.assertIn('重生复仇', creative.GUIDANCE)
        self.assertIn('golden path', creative.GUIDANCE)
        self.assertTrue(any('冰冷的眼神' in p for p in creative.AI_TASTE))


if __name__ == '__main__':
    unittest.main()
