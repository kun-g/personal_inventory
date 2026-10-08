"""Build a narrated test video from still photos so the pipeline can run before a real recording exists.

Spec JSON: [{"say": "讲解文字", "photos": ["/abs/a.jpg", ...]}, ...]
Each segment shows its photos (slow zoom, hard cut between photos) while macOS `say` reads the text.
"""
import argparse
import json
import subprocess
import tempfile
from pathlib import Path


def run(*cmd):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def duration(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', str(path)],
                         check=True, capture_output=True, text=True).stdout
    return float(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('spec')
    ap.add_argument('out')
    ap.add_argument('--voice', default='Tingting')
    args = ap.parse_args()
    spec = json.loads(Path(args.spec).read_text())
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        parts = []
        for n, seg in enumerate(spec):
            speech = tmp / f'say{n}.aiff'
            run('say', '-v', args.voice, '-o', str(speech), seg['say'])
            # Hold the last photo ~1.5 s after speech, like a user pausing before "下一个".
            total = duration(speech) + 1.5
            each = total / len(seg['photos'])
            clips = []
            for m, photo in enumerate(seg['photos']):
                clip = tmp / f'v{n}_{m}.mp4'
                frames = int(each * 30)
                run('ffmpeg', '-y', '-loop', '1', '-i', photo, '-t', f'{each:.3f}', '-r', '30', '-vf',
                    'scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2:white,'
                    f"zoompan=z='1+0.08*on/{frames}':d=1:s=720x1280:fps=30,format=yuv420p", str(clip))
                clips.append(clip)
            listing = tmp / f'list{n}.txt'
            listing.write_text(''.join(f"file '{c}'\n" for c in clips))
            video = tmp / f'seg{n}.mp4'
            run('ffmpeg', '-y', '-f', 'concat', '-safe', '0', '-i', str(listing), '-c', 'copy', str(video))
            part = tmp / f'part{n}.mp4'
            run('ffmpeg', '-y', '-i', str(video), '-i', str(speech), '-filter_complex', '[1]apad[a]', '-map', '0:v',
                '-map', '[a]', '-t', f'{total:.3f}', '-c:v', 'copy', '-c:a', 'aac', '-ar', '48000', str(part))
            parts.append(part)
        listing = tmp / 'all.txt'
        listing.write_text(''.join(f"file '{p}'\n" for p in parts))
        run('ffmpeg', '-y', '-f', 'concat', '-safe', '0', '-i', str(listing), '-c', 'copy', args.out)
    print(args.out, f'{duration(args.out):.1f}s')


if __name__ == '__main__':
    main()
