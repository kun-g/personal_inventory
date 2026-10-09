"""Local HTTP transport: private startup credential and a bounded SDK request body."""
import hmac
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
import uvicorn

MCP_HOSTS = ('127.0.0.1', '::1')
MCP_PORT = 8760
HTTP_MAX_BODY_BYTES = 32 * 1024 * 1024
HTTP_BODY_LIMIT_MESSAGE = 'HTTP MCP 单次 JSON 请求体最多 32 MiB（含 base64、所有照片及其他参数）；请缩小照片或分批提交'
HTTP_PHOTO_RULES = (HTTP_BODY_LIMIT_MESSAGE + '。HTTP 照片来源支持 base64 或公开 URL；'
                    'path 默认禁用，仅设置非空 INVENTORY_PHOTO_DIRS 时允许白名单目录内的路径；'
                    'HTTP 不接受 photo_id 来源。')


def validate_http_port(port, backend_url):
    backend = urlsplit(backend_url)
    backend_port = backend.port or (443 if backend.scheme == 'https' else 80)
    if port == 8765 or port == backend_port:
        raise ValueError('MCP HTTP 监听端口不能为 8765，也不能与库存后端端口相同')


def write_token(data_dir, host, port):
    """Atomically replace the credential without following an existing symlink."""
    data_dir = Path(data_dir)
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = data_dir / f'mcp-http-{host.replace(":", "_")}-{port}.token'
    token = secrets.token_urlsafe(32)
    fd, temporary = tempfile.mkstemp(prefix='.mcp-token-', dir=data_dir)
    try:
        with os.fdopen(fd, 'w') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(token + '\n')
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return token, target


class LocalHTTP:
    """Authenticate every HTTP request before the SDK parses or creates sessions."""

    def __init__(self, app, token):
        self.app = app
        self.token = token.encode('ascii')

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        credentials = [value for key, value in scope['headers'] if key.lower() == b'authorization']
        scheme, _, value = credentials[0].partition(b' ') if len(credentials) == 1 else (b'', b'', b'')
        if scheme.lower() != b'bearer' or not hmac.compare_digest(value, self.token):
            return await JSONResponse({'error': '需要有效的 MCP bearer token'}, status_code=401,
                headers={'WWW-Authenticate': 'Bearer'})(scope, receive, send)

        # Keep the SDK's streaming body limiter, including chunked requests, but
        # make its HTTP 413 actionable instead of returning an unspecified limit.
        rejected = False

        async def explain_limit(message):
            nonlocal rejected
            if message['type'] == 'http.response.start' and message['status'] == 413:
                rejected = True
                await JSONResponse({'error': HTTP_BODY_LIMIT_MESSAGE}, status_code=413)(scope, receive, send)
            elif not rejected:
                await send(message)

        await self.app(scope, receive, explain_limit)


def run_http(mcp, data_dir):
    host, port = mcp.settings.host, mcp.settings.port
    if host not in MCP_HOSTS:
        raise ValueError('MCP 只允许监听 127.0.0.1 或 ::1')
    family = socket.AF_INET6 if host == '::1' else socket.AF_INET
    # Bind before rotating the token: a duplicate start must not invalidate the
    # credential file used by a server already listening on this address.
    with socket.socket(family) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        listener.bind((host, port))
        listener.listen()
        token, path = write_token(data_dir, host, port)
        print(f'MCP HTTP bearer token 文件（0600，每次启动更新）：{path}', file=sys.stderr)
        app = LocalHTTP(mcp.streamable_http_app(), token)
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, proxy_headers=False))
        server.run(sockets=[listener])
