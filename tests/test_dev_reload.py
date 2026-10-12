import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from dev_reload import snapshot


def test_reload_replaces_child_and_stops_it(tmp_path):
    child = tmp_path/'child.py'
    events = tmp_path/'events'
    child.write_text("""import os,signal,time
from pathlib import Path
p=Path('events')
def emit(s):
 with p.open('a') as f:f.write(s+' '+str(os.getpid())+'\\n')
def stop(*args):
 emit('stop');raise SystemExit
signal.signal(signal.SIGTERM,stop)
emit('start')
while True:time.sleep(.02)
""")
    root = Path(__file__).resolve().parents[1]
    code = f"from dev_reload import supervise;from pathlib import Path;supervise({[sys.executable,str(child)]!r},Path({str(tmp_path)!r}),.05)"
    proc = subprocess.Popen([sys.executable,'-c',code],cwd=root,stdout=subprocess.DEVNULL)
    def wait_lines(n):
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            lines=events.read_text().splitlines() if events.exists() else []
            if len(lines)>=n:return lines
            time.sleep(.02)
        raise AssertionError('supervisor did not reach expected state')
    try:
        wait_lines(1)
        child.write_text(child.read_text()+'\n# edit\n')
        lines=wait_lines(3)
        assert [x.split()[0] for x in lines]==['start','stop','start']
        assert lines[0].split()[1]!=lines[2].split()[1]
        proc.send_signal(signal.SIGINT);proc.wait(timeout=5)
        assert wait_lines(4)[-1].startswith('stop ')
    finally:
        if proc.poll() is None:proc.terminate();proc.wait(timeout=7)


def test_watch_scope_ignores_data_and_detects_static_changes(tmp_path):
    (tmp_path/'data').mkdir();(tmp_path/'static').mkdir()
    initial=snapshot(tmp_path)
    (tmp_path/'data'/'record.py').write_text('private')
    assert snapshot(tmp_path)==initial
    path=tmp_path/'static'/'app.js';path.write_text('code')
    assert snapshot(tmp_path)!=initial
    path.unlink();assert snapshot(tmp_path)==initial


def test_watch_scope_includes_inventory_modules(tmp_path):
    nested = tmp_path / 'inventory' / 'live'
    nested.mkdir(parents=True)
    initial = snapshot(tmp_path)
    module = nested / 'recordings.py'
    module.write_text('value = 1\n')
    assert snapshot(tmp_path) != initial
    module.write_text('value = 2\n')
    assert snapshot(tmp_path) != initial
