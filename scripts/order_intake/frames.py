"""Pick scroll-video frames so each order card is fully visible at least once.

A scrolling list repeats most of the previous picture. Sampling every analysis frame would
send the same orders many times; sampling too sparsely cuts a card across the top and bottom
of every frame. Consecutive frames are aligned vertically, and a new frame is kept when the
scroll along the current direction reaches STRIDE_FRACTION of the picture height. A reversal
keeps the turning frame, so scrolling back does not drop the deepest position. That stride is
short enough that a card up to MAX_CARD_FRACTION of the frame still fits entirely inside some
kept picture, as long as a single sample step does not jump farther than the stride.
"""
import json
import subprocess
from pathlib import Path

SAMPLE_FPS = 10
ANALYSIS_WIDTH = 180
# Fixed status bar / title / home indicator, not part of the scrolling list.
CHROME_FRACTION = 0.15
# Cards taller than this fraction of the whole frame are not guaranteed to fit.
MAX_CARD_FRACTION = 0.45
# stride <= scrolling viewport - card, so each card is fully inside some kept frame.
STRIDE_FRACTION = 1 - CHROME_FRACTION - MAX_CARD_FRACTION
# A 1px remainder is a border, not a missed card. Larger motion still keeps the last frame.
STILL_DY = 1
HEADER_CROP = 0.10
FOOTER_CROP = 0.03
SEND_WIDTH = 900


def probe(video):
    out = subprocess.run(
        ['ffprobe', '-v', 'error', '-print_format', 'json', '-show_format', '-show_streams', str(video)],
        check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def display_size(info):
    stream = next(s for s in info['streams'] if s['codec_type'] == 'video')
    width, height = int(stream['width']), int(stream['height'])
    rotation = 0
    for side in stream.get('side_data_list', []):
        rotation = int(side.get('rotation', rotation) or 0)
    if abs(rotation) % 180 == 90:
        width, height = height, width
    return width, height


def stride_px(frame_height):
    return max(4, int(frame_height * STRIDE_FRACTION))


def integrate(shifts):
    offsets = [0]
    for dy in shifts[1:]:
        offsets.append(offsets[-1] + dy)
    return offsets


def _motion_sign(dy):
    if abs(dy) <= STILL_DY:
        return 0
    return 1 if dy > 0 else -1


def _runs(shifts):
    """Monotonic stretches of the scroll. A reversal starts a new run at the turning sample."""
    start = 0
    direction = 0
    runs = []
    for i in range(1, len(shifts)):
        sign = _motion_sign(shifts[i])
        if sign == 0:
            continue
        if direction == 0:
            direction = sign
            continue
        if sign != direction:
            runs.append((start, i - 1))
            start = i - 1
            direction = sign
    runs.append((start, len(shifts) - 1))
    return runs


def _cover_run(picked, offsets, start, end, stride):
    picked.add(start)
    last = start
    for i in range(start + 1, end + 1):
        if abs(offsets[i] - offsets[last]) > stride:
            if i - 1 != last:
                picked.add(i - 1)
                last = i - 1
            if abs(offsets[i] - offsets[last]) > stride:
                picked.add(i)
                last = i
    if abs(offsets[end] - offsets[start]) > STILL_DY:
        picked.add(end)


def pick_indices(shifts, frame_height):
    """Index the analysis samples to keep. shifts[i] scrolls sample i relative to i-1.

    Coverage follows the path actually visited, including the far end of a scroll that
    later reverses, rather than the net displacement from the start.
    """
    stride = stride_px(frame_height)
    offsets = integrate(shifts)
    picked = set()
    for start, end in _runs(shifts):
        _cover_run(picked, offsets, start, end, stride)
    if not picked:
        picked.add(0)
    return _fill_gaps(sorted(picked), offsets, stride)


def _fill_gaps(picked, offsets, stride):
    """Insert a middle sample when a multi-frame jump scrolls farther than the stride."""
    for _ in range(len(offsets)):
        inserted = False
        for i in range(len(picked) - 1):
            left, right = picked[i], picked[i + 1]
            if right <= left + 1 or abs(offsets[right] - offsets[left]) <= stride:
                continue
            target = (offsets[left] + offsets[right]) / 2
            middle = min(range(left + 1, right), key=lambda k: (abs(offsets[k] - target), k))
            picked.insert(i + 1, middle)
            inserted = True
            break
        if not inserted:
            return picked
    return picked


def _row_signal(raw, width, height):
    """Center-column samples of the scrolling area, one tuple of pixels per row."""
    top = int(height * HEADER_CROP)
    bottom = int(height * (1 - FOOTER_CROP))
    xs = range(width // 8, width * 7 // 8, max(1, width // 16))
    view = memoryview(raw)
    rows = []
    for y in range(top, bottom):
        base = y * width
        rows.append(tuple(view[base + x] for x in xs))
    return rows


def _sad(prev, curr, dy):
    if dy > 0:
        above, below = prev[dy:], curr[:len(curr) - dy]
    elif dy < 0:
        above, below = prev[:len(prev) + dy], curr[-dy:]
    else:
        above, below = prev, curr
    total = 0
    count = 0
    for left, right in zip(above, below):
        for a, b in zip(left, right):
            total += abs(a - b)
        count += len(left)
    return total / count if count else 1e9


def estimate_dy(prev, curr, max_dy):
    """Positive means the picture scrolled down (content moved up) by that many pixels."""
    if max_dy < 1 or not prev or not curr:
        return 0
    def better(score, dy):
        # Equal alignments: keep the smaller scroll so a repeating pattern does not jump a cycle.
        return score < best or (abs(score - best) <= 1e-6 and abs(dy) < abs(best_dy))

    best_dy = 0
    best = _sad(prev, curr, 0)
    for dy in range(-max_dy, max_dy + 1, 2):
        if dy == 0:
            continue
        score = _sad(prev, curr, dy)
        if better(score, dy):
            best, best_dy = score, dy
    for dy in range(best_dy - 1, best_dy + 2):
        if abs(dy) > max_dy or dy == best_dy:
            continue
        score = _sad(prev, curr, dy)
        if better(score, dy):
            best, best_dy = score, dy
    return best_dy


def _analysis_frames(video, info):
    width, height = display_size(info)
    analysis_h = max(2, int(round(ANALYSIS_WIDTH * height / width / 2)) * 2)
    proc = subprocess.Popen(
        ['ffmpeg', '-v', 'error', '-i', str(video), '-an', '-vf',
         f'fps={SAMPLE_FPS},scale={ANALYSIS_WIDTH}:{analysis_h},format=gray',
         '-f', 'rawvideo', '-'], stdout=subprocess.PIPE)
    size = ANALYSIS_WIDTH * analysis_h
    frames = []
    try:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            frames.append(_row_signal(buf, ANALYSIS_WIDTH, analysis_h))
    finally:
        proc.stdout.close()
        proc.wait()
    if proc.returncode:
        raise SystemExit(f'抽帧失败：ffmpeg 退出码 {proc.returncode}')
    return frames, analysis_h


def plan_frames(video):
    """Return kept analysis samples: index (1-based), time in seconds, estimated scroll."""
    info = probe(video)
    signals, analysis_h = _analysis_frames(video, info)
    if not signals:
        raise SystemExit('视频里没有画面')
    max_dy = max(8, int(analysis_h * 0.22))
    shifts = [0]
    for prev, curr in zip(signals, signals[1:]):
        shifts.append(estimate_dy(prev, curr, max_dy))
    offsets = integrate(shifts)
    kept = pick_indices(shifts, analysis_h)
    return {
        'fps': SAMPLE_FPS,
        'analysis_height': analysis_h,
        'stride_px': stride_px(analysis_h),
        'frames': [{'index': n, 't': round(sample / SAMPLE_FPS, 3), 'scroll_px': offsets[sample]}
                   for n, sample in enumerate(kept, 1)],
    }


def grab(video, t, path, width=SEND_WIDTH):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ['ffmpeg', '-y', '-v', 'error', '-i', str(video), '-ss', f'{t:.3f}', '-frames:v', '1',
         '-vf', f"scale='min({width},iw)':-2", '-q:v', '2', str(path)],
        check=True)


def select_frames(video, out):
    """Write frames/frame_NNN.jpg and frames.json. Paths in the manifest are relative to out."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    plan = plan_frames(video)
    for frame in plan['frames']:
        relative = f"frames/frame_{frame['index']:03d}.jpg"
        grab(video, frame['t'], out / relative)
        frame['file'] = relative
    (out / 'frames.json').write_text(json.dumps(plan, ensure_ascii=False, indent=1))
    return plan
