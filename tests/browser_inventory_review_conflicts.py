"""Synthetic regressions for conflict recovery and per-item pending filters."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, expect
from scripts.inventory_review.server import ReviewStore, make_server
from test_inventory_review import make_review, payload, round_for


def run():
    with tempfile.TemporaryDirectory(prefix='bulk-review-conflicts-') as directory:
        path = Path(directory)
        make_review(path)
        store = ReviewStore(path)
        server = make_server(store)
        assert server.server_port not in (8765, 8791)
        server.RequestHandlerClass.log_message = lambda *args: None
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.environ.get('CHROME_PATH', pw.chromium.executable_path), headless=True)
                page = browser.new_page(viewport={'width': 390, 'height': 844})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(f'http://127.0.0.1:{server.server_port}')
                expect(page.locator('.card')).to_have_count(4)

                def save():
                    page.locator('#save').click()
                    expect(page.locator('#banner')).to_contain_text('核对已保存')

                def reload():
                    page.reload()
                    expect(page.locator('#save')).to_be_visible()

                def remote_note(note):
                    remote = store.read_answers()
                    remote['answers']['A01'] = {'choice': 'ignore', 'name': '蓝色盒', 'notes': note}
                    store.save(payload(store, remote['answers'], remote['revision']))

                def edit_note(id, note):
                    if not page.locator(f'[data-id="{id}"] .body').count():
                        page.locator(f'[data-toggle="{id}"]').click()
                    page.locator('[data-field="notes"]').fill(note)

                # A first reshoot remains pending without any processing document.
                page.locator('[data-id="A01"] [data-act="confirm"]').click()
                page.locator('[data-id="A03"] [data-act="reshoot"]').click()
                page.locator('[data-id="A02"] [data-act="new"]').click()
                page.locator('[data-id="A04"] [data-act="ignore"]').click()
                page.locator('#open-only').check()
                expect(page.locator('[data-id="A03"].card')).to_have_count(1)
                expect(page.locator('[data-id="A02"].card')).to_have_count(1)
                expect(page.locator('[data-id="A04"].card')).to_have_count(0)
                save()
                store.append_round(round_for(store.read_answers(), kind='existing', review_id='A01', item_id='old-a'))
                page.locator('#refresh-receipt').click()
                expect(page.locator('#processing-summary')).to_contain_text('实际库存回执 1 项')
                expect(page.locator('[data-id="A03"].card')).to_have_count(1)
                expect(page.locator('[data-id="A02"].card')).to_have_count(1)
                expect(page.locator('[data-id="A04"].card')).to_have_count(0)
                page.locator('#open-only').uncheck()

                # A02 draft is never merged; an unrelated successful save cannot settle it.
                edit_note('A02', 'FIRST-UNMERGED-NOTE')
                remote_note('server revision one')
                reload()
                expect(page.locator('#restore-conflict')).to_be_visible()
                # Local archives from the previous tool version did not have IDs.
                page.evaluate('''() => {
                    const archive = JSON.parse(localStorage.getItem(CONFLICT_KEY));
                    archive.forEach(draft => delete draft.conflict_id);
                    localStorage.setItem(CONFLICT_KEY, JSON.stringify(archive));
                }''')
                reload()
                first_id = page.locator('#conflict-choice').input_value()
                edit_note('A03', 'unrelated saved annotation')
                save()
                reload()
                expect(page.locator('#restore-conflict')).to_be_visible()
                assert page.evaluate('state.conflict.resolved_revision') is None

                # Another stale draft remains selectable alongside the first one.
                edit_note('A04', 'SECOND-UNMERGED-NOTE')
                remote_note('server revision two')
                reload()
                expect(page.locator('#conflict-choice option')).to_have_count(2)
                second_id = page.locator('#conflict-choice option').nth(1).get_attribute('value')
                page.locator('#conflict-choice').select_option(second_id)
                assert page.evaluate('state.conflict.conflict_id') == second_id
                page.locator('#conflict-choice').select_option(first_id)
                artifacts = Path(__file__).resolve().parents[1] / 'artifacts/issue-89'
                artifacts.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(artifacts / 'review1-mobile-conflicts.png'))
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.set_viewport_size({'width': 1365, 'height': 900})
                page.screenshot(path=str(artifacts / 'review1-desktop-conflicts.png'))
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                with page.expect_download() as download_info:
                    page.locator('#download-conflict').click()
                archive = json.loads(Path(download_info.value.path()).read_text())['archive']
                assert {draft['conflict_id'] for draft in archive} == {first_id, second_id}
                assert archive[0]['answers']['A02']['notes'] == 'FIRST-UNMERGED-NOTE'
                assert archive[1]['answers']['A04']['notes'] == 'SECOND-UNMERGED-NOTE'

                # A merge begun after an unrelated request went out is not in that response.
                held = []
                def hold(route):
                    if route.request.method == 'POST':
                        held.append((route, route.fetch()))
                    else:
                        route.continue_()
                edit_note('A03', 'another unrelated annotation')
                page.route('**/api/answers', hold)
                page.locator('#save').click()
                page.wait_for_function('saving === true')
                assert held
                page.locator('#restore-conflict').click()
                expect(page.locator('.merge-conflict')).to_have_count(0)
                route, response = held.pop()
                route.fulfill(response=response)
                expect(page.locator('#banner')).to_contain_text('新修改仍待保存')
                expect(page.locator('#conflict-choice option')).to_have_count(2)
                page.unroute('**/api/answers', hold)
                # Persisted merge provenance survives reload, then settles only this draft.
                reload()
                save()
                assert store.read_answers()['answers']['A02']['notes'] == 'FIRST-UNMERGED-NOTE'
                reload()
                expect(page.locator('#conflict-choice option')).to_have_count(1)
                assert page.locator('#conflict-choice').input_value() == second_id
                archived = page.evaluate('JSON.parse(localStorage.getItem(CONFLICT_KEY))')
                assert next(d for d in archived if d['conflict_id'] == first_id)['resolved_revision'] > 0
                assert 'resolved_revision' not in next(d for d in archived if d['conflict_id'] == second_id)

                # An overwritten merge result does not count as saving that merge.
                page.locator('#restore-conflict').click()
                expect(page.locator('.merge-conflict')).to_have_count(0)
                edit_note('A04', 'overrode second merge')
                save()
                reload()
                expect(page.locator('#restore-conflict')).to_be_visible()
                page.locator('#restore-conflict').click()
                expect(page.locator('.merge-conflict')).to_have_count(1)
                page.locator('[data-resolve][data-side="local"]').click()
                save()
                assert store.read_answers()['answers']['A04']['notes'] == 'SECOND-UNMERGED-NOTE'
                reload()
                expect(page.locator('#conflict-bar')).to_have_count(0)
                assert all(d.get('resolved_revision') for d in page.evaluate('JSON.parse(localStorage.getItem(CONFLICT_KEY))'))
                assert not errors, errors
                browser.close()
            print('bulk review conflict/pending browser regressions passed')
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    run()
