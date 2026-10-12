"""Development supervisor: one server process, no debugger or duplicate workers."""
import signal
import subprocess
import time
from pathlib import Path


def snapshot(root):
    paths = list(root.glob('*.py'))
    inventory = root / 'inventory'
    if inventory.is_dir():
        paths.extend(inventory.rglob('*.py'))
    paths.extend((root / 'static').rglob('*'))
    result = {}
    for p in paths:
        try:
            if p.is_file() and p.suffix in {'.py', '.js', '.css', '.html'}:
                stat = p.stat()
                result[str(p)] = (stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            pass  # Editors can replace a file between listing and stat.
    return result


def supervise(command, root, interval=0.5):
    stopping = False
    child = None

    def stop_requested(signum, frame):
        nonlocal stopping
        stopping = True

    def stop_child():
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()

    previous = {sig: signal.signal(sig, stop_requested)
                for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        baseline = snapshot(root)
        child = subprocess.Popen(command, cwd=root)
        print('开发模式：代码保存后自动重启；浏览器请手动刷新。Ctrl+C 停止。', flush=True)
        while not stopping:
            time.sleep(interval)
            current = snapshot(root)
            if current != baseline:
                # Wait for a quiet interval so an editor's multi-file save causes one restart.
                while not stopping:
                    time.sleep(interval)
                    latest = snapshot(root)
                    if latest == current:
                        break
                    current = latest
                if stopping:
                    break
                print('检测到代码更新，正在重启服务…', flush=True)
                stop_child()
                baseline = current
                child = subprocess.Popen(command, cwd=root)
            elif child.poll() is not None:
                # Avoid an endless restart loop for a bad port or syntax error.
                print('服务已退出；修正并保存代码后将重新启动。', flush=True)
                while not stopping and snapshot(root) == baseline:
                    time.sleep(interval)
    finally:
        stop_child()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
