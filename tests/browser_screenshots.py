"""Capture 390px screenshots of the five areas against THIS worktree's data snapshot.

Read-only: logs in, navigates, opens one item sheet; never mutates data.
Run after starting the worktree server (source .inventory.env; .venv/bin/python app.py --port $INVENTORY_PORT):
    CHROME_PATH='/abs/path/to/chrome' .venv/bin/python tests/browser_screenshots.py [port]
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / 'artifacts' / 'ui-kimi'
ARTIFACTS.mkdir(parents=True, exist_ok=True)
CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'

port = sys.argv[1] if len(sys.argv) > 1 else os.environ.get('INVENTORY_PORT', '8781')
base = f'http://127.0.0.1:{port}'
password = (ROOT / 'data' / 'access-code.txt').read_text().strip()

with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True)
    context = browser.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, device_scale_factor=2)
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.goto(base)
    page.locator('#login-password').fill(password)
    page.locator('#login-form button[type="submit"], #login-form button').first.click()
    expect(page.locator('#app')).to_be_visible()

    def shot(name):
        page.wait_for_timeout(400)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), f'{name} 出现横向滚动'
        page.screenshot(path=str(ARTIFACTS / f'{name}.png'), full_page=True)
        print('saved', name)

    page.locator('#tab-collect').click()
    expect(page.locator('#collect-view')).to_be_visible()
    shot('1-collect')

    page.locator('#tab-review').click()
    expect(page.locator('#review-view')).to_be_visible()
    page.wait_for_timeout(600)
    shot('2-review')

    page.locator('#tab-inventory').click()
    expect(page.locator('#inventory-view')).to_be_visible()
    page.locator('.item-card').first.wait_for()
    page.wait_for_timeout(600)
    shot('3-inventory')

    page.locator('.item-card').first.click()
    expect(page.locator('#item-sheet')).to_be_visible()
    page.wait_for_timeout(500)
    page.locator('#item-sheet').screenshot(path=str(ARTIFACTS / '4-item-detail.png'))
    print('saved 4-item-detail')
    page.locator('#item-close').click()
    expect(page.locator('#item-sheet')).to_be_hidden()

    page.locator('#tab-locations').click()
    expect(page.locator('#locations-view')).to_be_visible()
    page.locator('.location-row').first.wait_for()
    shot('5-locations')

    assert not errors, errors
    print('PASS: five 390px screenshots in', ARTIFACTS)
    browser.close()
