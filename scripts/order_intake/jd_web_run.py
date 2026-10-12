"""Resume JD details then SKU parameters serially, with adaptive pacing."""
import argparse
import json
import os
from pathlib import Path
import time

from .jd_web import (CapturePacer, CapturePaused, CollectorBusy, Orca,
                     collect_details, collect_products, collector_lock,
                     record_pause, write_private)
from .jd_web_report import build


class Progress:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.out = self.root / 'web'
        self.stage = 'details'
        self.last_tick = 0
        self.last_report_counts = (-15, -10)

    def update(self, force=False, status='running', reason=None):
        now = time.time()
        if not force and now - self.last_tick < 10:
            return
        self.last_tick = now
        details = json.loads((self.out / 'detail-index.json').read_text())['orders']
        captured = sum(v['status'] == 'captured' for v in details.values())
        parameters = 0
        for path in (self.out / 'products').glob('*.json'):
            if not path.name.endswith('.snapshot.json'):
                data = json.loads(path.read_text())
                parameters += data.get('status') != 'verification_required'
        pace_path = self.out / 'pace.json'
        pace = json.loads(pace_path.read_text()) if pace_path.exists() else {}
        labels = {'running': '正在慢速采集订单详情' if self.stage == 'details' else '正在慢速补充商品参数',
                  'paused':'采集已暂停，断点已保存',
                  'finished_with_gaps':'网页队列已处理完，剩余缺口待补',
                  'finished':'网页队列已处理完，资料待核对'}
        state = {'status':status, 'status_label':labels[status], 'stage':self.stage,
                 'pid':os.getpid(), 'updated_at':now, 'detail_count':captured,
                 'product_pages_processed':parameters,
                 'next_visit_at':pace.get('next_visit_at'), 'reason':reason}
        # Counts come from the saved list, not from a hard-coded expected total.
        state['list_count'] = len(json.loads((self.out / 'list-index.json').read_text())['orders'])
        write_private(self.out / 'runner.json', state)
        session = json.loads((self.out / 'session.json').read_text())
        session.update(status=status, detail_count=captured, capture_stage=self.stage)
        write_private(self.out / 'session.json', session)
        if (force or captured - self.last_report_counts[0] >= 15
                or parameters - self.last_report_counts[1] >= 10):
            # Periodic reports only use local image bytes; no extra site visits
            # or a burst of image downloads while the browser is being paced.
            build(self.root, download_images=False)
            self.last_report_counts = (captured, parameters)
            print(json.dumps({'status':status, 'stage':self.stage,
                              'details':captured, 'product_pages':parameters}), flush=True)


def run(root):
    progress = Progress(root)
    out = progress.out
    with collector_lock(out):
        session = json.loads((out / 'session.json').read_text())
        page = session['detail_page']
        try:
            if (out / 'STOP').exists():
                raise CapturePaused('STOP file present; human verification must be checked before resuming')
            progress.update(force=True)
            browser = Orca(page, pacer=CapturePacer(out, 'details', progress=progress.update))
            details = collect_details(browser, out)
            progress.stage = 'products'
            progress.update(force=True)
            page = session['product_page']
            browser = Orca(page, pacer=CapturePacer(out, 'products', interval=30,
                max_interval=120, progress=progress.update))
            collect_products(browser, out)
            status = 'finished' if details['complete'] else 'finished_with_gaps'
            progress.update(force=True, status=status)
        except (CapturePaused, KeyboardInterrupt) as error:
            reason = str(error) or 'Interrupted; checkpoint retained'
            record_pause(out, page, progress.stage, reason)
            progress.update(force=True, status='paused', reason=reason)
            return 2
        except Exception as error:
            # No automatic retry loop on unknown failures or browser disconnects.
            reason = f'Unexpected {type(error).__name__}; inspect local capture before resuming'
            record_pause(out, page, progress.stage, reason)
            progress.update(force=True, status='paused', reason=reason)
            raise
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    args = parser.parse_args()
    try:
        raise SystemExit(run(args.root))
    except CollectorBusy as error:
        parser.exit(2, str(error) + '\n')
