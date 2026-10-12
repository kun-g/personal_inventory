"""Step 2: split the video into one segment per physical item, using narration corrected by what the camera shows.

Run with the app venv (needs httpx + Pillow):
  .venv/bin/python scripts/video_intake/segment.py VIDEO OUT_DIR

Reads transcript.json / frames.json from extract.py. Writes segments.json and keyframe sheets.
The segmentation rules live in inventory.live.intake so the app can call the same function.
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT))
import claude_api  # noqa: E402
from inventory.live.intake import fmt, segment_items  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('video')
    parser.add_argument('out')
    parser.add_argument('--reuse', action='store_true', help='re-parse segment_response.txt instead of calling the model')
    args = parser.parse_args()

    def complete(content, system, max_tokens):
        return claude_api.call(content, system, max_tokens=max_tokens)

    segments = segment_items(args.video, args.out, complete=complete, reuse=args.reuse)
    for segment in segments:
        said = ' / '.join(line['text'] for line in segment['narration']) or '（无讲解）'
        print(f"{segment['id']} {fmt(segment['start'])}-{fmt(segment['end'])} {segment['label']} | {said} | frames {segment['frame_candidates']}")


if __name__ == '__main__':
    main()
