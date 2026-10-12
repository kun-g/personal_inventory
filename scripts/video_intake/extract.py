"""Step 1: audio + timestamped transcript + per-frame sharpness/motion/scene statistics.

Run with:
  uv run --with mlx-whisper --with pillow python scripts/video_intake/extract.py VIDEO OUT_DIR

Outputs in OUT_DIR (keep it under the Git-ignored artifacts/video_intake/):
  audio.wav         16 kHz mono
  transcript.json   whisper segments with word timestamps
  transcript.txt    one "[mm:ss.s-mm:ss.s] text" line per segment, for humans
  frames.json       sampled analysis frames: t, sharpness, motion, scene_score
  probe.json        ffprobe output
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from inventory.live.intake import extract_to  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('video')
    parser.add_argument('out')
    parser.add_argument('--model', default='mlx-community/whisper-large-v3-turbo')
    parser.add_argument('--skip-transcribe', action='store_true')
    args = parser.parse_args()
    result = extract_to(args.video, args.out, model=args.model, skip_transcribe=args.skip_transcribe)
    duration = float(result['probe']['format']['duration'])
    print(f"duration {duration:.1f}s, {len(result['frames'])} analysis frames")


if __name__ == '__main__':
    main()
