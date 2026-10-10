"""Local HTTP transport: private startup credential and a bounded SDK request body."""
from contextlib import asynccontextmanager, contextmanager
import errno
import fcntl
import hmac
import os
from pathlib import Path
import secrets
import socket
import stat
import sys
import tempfile
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
import uvicorn

from inventory.errors import DomainError

MCP_HOSTS = ('127.0.0.1', '::1')
MCP_PORT = 8760
HTTP_MAX_BODY_BYTES = 32 * 1024 * 1024
HTTP_BODY_LIMIT_MESSAGE = 'HTTP MCP 单次 JSON 请求体最多 32 MiB（含 base64、所有照片及其他参数）；请缩小照片或分批提交'
HTTP_PHOTO_RULES = (HTTP_BODY_LIMIT_MESSAGE + '。HTTP 照片来源支持 base64 或公开 URL；'
                    'path 默认禁用，仅设置非空 INVENTORY_PHOTO_DIRS 时允许白名单目录内的路径；'
                    'HTTP 不接受 photo_id 来源。')


def validate_http_port(port, backend_url):
    try:
        backend = urlsplit(backend_url)
        backend_port = backend.port
        if (backend.scheme not in ('http', 'https') or not backend.hostname
                or backend_port == 0):
            raise ValueError
        backend_port = backend_port or (443 if backend.scheme == 'https' else 80)
    except (TypeError, ValueError):
        raise ValueError('库存后端 URL 无效；请使用带有效端口的 HTTP(S) 地址') from None
    if port == 8765 or port == backend_port:
        raise ValueError('MCP HTTP 监听端口不能为 8765，也不能与库存后端端口相同')


def validate_http_listener(host, port, backend_url=None):
    if host not in MCP_HOSTS:
        raise ValueError('MCP 只允许监听 127.0.0.1 或 ::1')
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError('MCP 监听端口必须在 1–65535 之间')
    if backend_url is not None:
        validate_http_port(port, backend_url)


@contextmanager
def _token_lock(target):
    # Keep this empty lock file: unlinking it could split waiters across inodes.
    fd = os.open(target.with_suffix('.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'r+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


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
        with _token_lock(target):
            os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return token, target


def remove_token(path, token):
    """Check ownership and unlink under the same interprocess lock as publication."""
    with _token_lock(path):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return
        except OSError as exc:
            if exc.errno == errno.ELOOP:  # A replacement symlink is not ours.
                return
            raise
        with os.fdopen(fd, 'rb') as stream:
            expected = (token + '\n').encode('ascii')
            if (stat.S_ISREG(os.fstat(stream.fileno()).st_mode)
                    and hmac.compare_digest(stream.read(len(expected) + 1), expected)):
                path.unlink()


class HTTPListenError(RuntimeError):
    pass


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
            return await JSONResponse(DomainError('auth_required', '需要有效的 MCP bearer token').to_dict(), status_code=401,
                headers={'WWW-Authenticate': 'Bearer'})(scope, receive, send)

        # Keep the SDK's streaming body limiter, including chunked requests, but
        # make its HTTP 413 actionable instead of returning an unspecified limit.
        rejected = False

        async def explain_limit(message):
            nonlocal rejected
            if message['type'] == 'http.response.start' and message['status'] == 413:
                rejected = True
                await JSONResponse(DomainError('payload_too_large', HTTP_BODY_LIMIT_MESSAGE).to_dict(),
                                   status_code=413)(scope, receive, send)
            elif not rejected:
                await send(message)

        await self.app(scope, receive, explain_limit)


def run_http(mcp, data_dir):
    host, port = mcp.settings.host, mcp.settings.port
    validate_http_listener(host, port)
    family = socket.AF_INET6 if host == '::1' else socket.AF_INET
    # Bind before rotating the token: a duplicate start must not invalidate the
    # credential file used by a server already listening on this address.
    with socket.socket(family) as listener:
        # Darwin permits a specific bind over an existing wildcard listener when
        # SO_REUSEADDR is set. Require an exclusive bind there before publishing a token.
        if sys.platform != 'darwin':
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        try:
            listener.bind((host, port))
            listener.listen()
        except OSError as exc:
            authority = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
            detail = ('端口已被占用；请停止已有服务或选择其他 --port' if exc.errno == errno.EADDRINUSE
                      else f'监听失败（{exc.strerror or "系统拒绝绑定"}）；请检查地址和端口')
            raise HTTPListenError(f'MCP HTTP 无法监听 {authority}：{detail}') from None
        token, path = write_token(data_dir, host, port)

        def cleanup_token():
            remove_token(path, token)

        try:
            print(f'MCP HTTP bearer token 文件（0600，每次启动更新）：{path}', file=sys.stderr)
            sdk_app = mcp.streamable_http_app()
            sdk_lifespan = sdk_app.router.lifespan_context

            @asynccontextmanager
            async def lifespan(app):
                try:
                    async with sdk_lifespan(app) as state:
                        yield state
                finally:
                    # Uvicorn re-raises SIGTERM after shutdown; clean up before
                    # that signal can terminate the process without Python finally.
                    cleanup_token()

            sdk_app.router.lifespan_context = lifespan
            app = LocalHTTP(sdk_app, token)
            server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, proxy_headers=False))
            server.run(sockets=[listener])
        finally:
            cleanup_token()
