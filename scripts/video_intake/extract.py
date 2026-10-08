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
import json
import subprocess
from pathlib import Path

import numpy as np

SAMPLE_FPS = 4
ANALYSIS_W = 320
# Simplified-Chinese priming: large-v3 otherwise drifts into traditional characters on short clips.
PROMPT = '以下是普通话的物品清点讲解，使用简体中文。例如：这一段是卧室书桌抽屉。下一个，ESP32 开发板，一块。'


def probe(video):
    out = subprocess.run(['ffprobe', '-v', 'error', '-print_format', 'json', '-show_format', '-show_streams', str(video)],
                         check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def display_size(info):
    v = next(s for s in info['streams'] if s['codec_type'] == 'video')
    w, h = v['width'], v['height']
    rotation = 0
    for side in v.get('side_data_list', []):
        rotation = int(side.get('rotation', rotation) or 0)
    if abs(rotation) % 180 == 90:
        w, h = h, w
    return w, h


def extract_audio(video, out):
    subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', str(video), '-vn', '-ac', '1', '-ar', '16000', str(out)], check=True)


def transcribe(audio, model):
    import mlx_whisper
    result = mlx_whisper.transcribe(str(audio), path_or_hf_repo=model, language='zh', word_timestamps=True,
                                    initial_prompt=PROMPT, condition_on_previous_text=False)
    segments = [{'start': round(s['start'], 2), 'end': round(s['end'], 2), 'text': s['text'].strip(),
                 'words': [{'start': round(w['start'], 2), 'end': round(w['end'], 2), 'word': w['word']} for w in s.get('words', [])],
                 'no_speech_prob': round(s.get('no_speech_prob', 0), 3)}
                for s in result['segments'] if s['text'].strip()]
    return {'language': result.get('language'), 'model': model, 'segments': segments}


def frame_stats(video, info):
    """Decode small grayscale frames once; ffmpeg autorotates so phone portrait video stays upright."""
    w, h = display_size(info)
    ah = int(round(ANALYSIS_W * h / w / 2)) * 2
    proc = subprocess.Popen(['ffmpeg', '-v', 'error', '-i', str(video), '-an', '-vf',
                             f'fps={SAMPLE_FPS},scale={ANALYSIS_W}:{ah},format=gray', '-f', 'rawvideo', '-'],
                            stdout=subprocess.PIPE)
    size = ANALYSIS_W * ah
    rows, prev, prev_hist = [], None, None
    n = 0
    while True:
        buf = proc.stdout.read(size)
        if len(buf) < size:
            break
        f = np.frombuffer(buf, np.uint8).reshape(ah, ANALYSIS_W).astype(np.float32)
        # Laplacian variance: higher = sharper (motion blur and defocus both lower it).
        lap = (-4 * f[1:-1, 1:-1] + f[:-2, 1:-1] + f[2:, 1:-1] + f[1:-1, :-2] + f[1:-1, 2:])
        hist = np.histogram(f, bins=32, range=(0, 256))[0].astype(np.float32)
        hist /= hist.sum()
        rows.append({'t': round(n / SAMPLE_FPS, 2), 'sharpness': round(float(lap.var()), 1),
                     'motion': round(float(np.abs(f - prev).mean()), 2) if prev is not None else 0.0,
                     # Histogram distance catches cuts/pans to a different object even when motion is low.
                     'scene_score': round(float(0.5 * np.abs(hist - prev_hist).sum()), 3) if prev_hist is not None else 0.0})
        prev, prev_hist = f, hist
        n += 1
    proc.wait()
    return rows


def fmt(t):
    return f'{int(t // 60):02d}:{t % 60:04.1f}'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('out')
    ap.add_argument('--model', default='mlx-community/whisper-large-v3-turbo')
    ap.add_argument('--skip-transcribe', action='store_true')
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    info = probe(args.video)
    (out / 'probe.json').write_text(json.dumps(info, indent=1))
    if not args.skip_transcribe:
        extract_audio(args.video, out / 'audio.wav')
        tr = transcribe(out / 'audio.wav', args.model)
        (out / 'transcript.json').write_text(json.dumps(tr, ensure_ascii=False, indent=1))
        (out / 'transcript.txt').write_text(''.join(f"[{fmt(s['start'])}-{fmt(s['end'])}] {s['text']}\n" for s in tr['segments']))
    rows = frame_stats(args.video, info)
    (out / 'frames.json').write_text(json.dumps({'fps': SAMPLE_FPS, 'size': display_size(info), 'frames': rows}))
    print(f"duration {float(info['format']['duration']):.1f}s, {len(rows)} analysis frames")


if __name__ == '__main__':
    main()
