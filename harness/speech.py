"""Speech generation, independent transcription and conservative comparisons."""
import argparse
import asyncio
import difflib
import json
from pathlib import Path


from harness.media import normalize

VOICE = 'zh-CN-YunxiNeural'
BOUNDARY = 'WordBoundary'


class InvalidSpeech(RuntimeError):
    """A completed response without usable speech cannot be fixed by a transport retry."""


async def synthesize(text, directory):
    import edge_tts  # Needed only by the real network TTS worker.
    from aiohttp import ClientConnectionError
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    audio_path, words_path = directory / 'speech.mp3', directory / 'words.json'
    for attempt in range(3):
        audio_path.unlink(missing_ok=True)
        words_path.unlink(missing_ok=True)
        try:
            communicator = edge_tts.Communicate(text, VOICE, boundary=BOUNDARY)
            events = []
            # A stalled stream has a separate deadline from the 300s worker process.
            async with asyncio.timeout(60):
                with audio_path.open('xb') as audio:
                    async for event in communicator.stream():
                        if event['type'] == 'audio':
                            audio.write(event['data'])
                        elif event['type'] == 'WordBoundary':
                            events.append({'start': event['offset'] / 10_000_000,
                                           'end': (event['offset'] + event['duration']) / 10_000_000,
                                           'text': event['text']})
            if not events or audio_path.stat().st_size < 1000:
                raise InvalidSpeech('TTS returned no word boundaries or audio shorter than 1000 bytes')
            words_path.write_text(json.dumps(events, ensure_ascii=False))
            return
        except Exception as exc:
            audio_path.unlink(missing_ok=True)
            words_path.unlink(missing_ok=True)
            if not isinstance(exc, (ConnectionError, ClientConnectionError, TimeoutError)) or attempt == 2:
                raise
            await asyncio.sleep(2 + attempt * 3)


def compare(expected, observed):
    """Report edits explicitly; similar names are unresolved, never auto rewritten."""
    left, right = normalize(expected), normalize(observed)
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=False)
    edits = [{'expected': left[a:b], 'observed': right[c:d], 'source_span': [a, b]}
             for tag, a, b, c, d in matcher.get_opcodes() if tag != 'equal']
    return {'status': 'passed' if not edits else 'uncertain', 'edits': edits,
            'similarity': matcher.ratio(), 'expected_characters': len(left),
            'observed_characters': len(right), 'normalization': 'punctuation-only; numbers and negation retained'}


def transcribe(path, output, model):
    import mlx_whisper  # Large optional runtime is loaded only in the ASR worker.
    result = mlx_whisper.transcribe(str(path), path_or_hf_repo=model, language='zh',
                                   word_timestamps=True, condition_on_previous_text=False,
                                   temperature=0, initial_prompt=None)
    Path(output).write_text(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['tts', 'asr'])
    parser.add_argument('input')
    parser.add_argument('output')
    parser.add_argument('--model', default='mlx-community/whisper-turbo')
    args = parser.parse_args()
    if args.mode == 'tts':
        asyncio.run(synthesize(Path(args.input).read_text(), args.output))
    else:
        transcribe(args.input, args.output, args.model)
