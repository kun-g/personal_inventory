"""Access login on mobile: local RSA/JWKS, temporary inventory, ephemeral port."""
from contextlib import contextmanager
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app

TEAM = 'browser-test.cloudflareaccess.com'
AUD = 'browser-test-audience'
CHROME = '/Users/kun/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
public_key = {**jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True), 'kid': 'test'}
assertion = jwt.encode({'iss': f'https://{TEAM}', 'aud': [AUD],
                        'nbf': int(time.time()) - 60, 'exp': int(time.time()) + 300},
                       key, algorithm='RS256', headers={'kid': 'test'})
calls = []


@contextmanager
def jwks(method, url, **kwargs):
    assert method == 'GET' and url == f'https://{TEAM}/cdn-cgi/access/certs'
    calls.append(url)
    response = httpx.Response(200, json={'keys': [public_key]}, request=httpx.Request(method, url))
    try:
        yield response
    finally:
        response.close()


env = {k: v for k, v in os.environ.items() if not k.startswith('INVENTORY_')}
env.update(INVENTORY_CF_ACCESS_TEAM_DOMAIN=TEAM, INVENTORY_CF_ACCESS_AUD=AUD)
with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, env, clear=True), patch('web.cf_access.httpx.stream', jwks):
    app = create_app(Path(temp) / 'data', password='browser-test', testing=True)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    assert server.server_port != 8765
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ.get('CHROME_PATH', CHROME), headless=True)
            context = browser.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True,
                                          extra_http_headers={'Cf-Access-Jwt-Assertion': assertion})
            context.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base + '/') else route.abort())
            page = context.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(base)
            expect(page.locator('#shell')).to_be_visible()
            expect(page.locator('#view-batch')).to_be_visible()
            expect(page.locator('#login')).to_be_hidden()
            assert not any(cookie['name'] == 'session' for cookie in context.cookies())
            assert page.evaluate("""async () => {
                const r = await fetch('/api/locations', {method: 'POST',
                    headers: {'Content-Type': 'application/json', 'X-Inventory-Client': 'web'},
                    body: JSON.stringify({id: crypto.randomUUID(), name: '浏览器测试', code: 'TEST'})});
                return r.status;
            }""") == 201
            # Removing the Access assertion must not leave a durable login.
            context.set_extra_http_headers({})
            page.reload()
            expect(page.locator('#login')).to_be_visible()
            expect(page.locator('#shell')).to_be_hidden()
            page.locator('#password').fill('browser-test')
            page.locator('#login-form button').click()
            expect(page.locator('#shell')).to_be_visible()
            assert not errors, errors
            assert len(calls) == 1
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
print('Access browser smoke passed: direct entry, write, no JWT session, password fallback')
