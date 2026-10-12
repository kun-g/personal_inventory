"""Isolated mlx-whisper process. The app starts it with a list of arguments, not a shell."""
import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('audio')
    parser.add_argument('output')
    parser.add_argument('--model', default='mlx-community/whisper-large-v3-turbo')
    parser.add_argument('--prompt', default='')
    args = parser.parse_args()
    import mlx_whisper
    result = mlx_whisper.transcribe(
        args.audio, path_or_hf_repo=args.model, language='zh', word_timestamps=True,
        initial_prompt=args.prompt, condition_on_previous_text=False)
    segments = [{'start': round(segment['start'], 2), 'end': round(segment['end'], 2),
                 'text': segment['text'].strip(),
                 'words': [{'start': round(word['start'], 2), 'end': round(word['end'], 2), 'word': word['word']}
                           for word in segment.get('words', [])],
                 'no_speech_prob': round(segment.get('no_speech_prob', 0), 3)}
                for segment in result['segments'] if segment['text'].strip()]
    payload = {'language': result.get('language'), 'model': args.model, 'segments': segments}
    Path(args.output).write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')


if __name__ == '__main__':
    main()
