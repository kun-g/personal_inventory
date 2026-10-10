"""Explicit external-access configuration for the local HTTP application."""
import ipaddress
import os
from urllib.parse import urlsplit

from werkzeug.middleware.proxy_fix import ProxyFix
from web.cf_access import AccessJWT


def _allowed_origins(value):
    if not value.strip():
        return frozenset()
    origins = set()
    for origin in value.split(','):
        origin = origin.strip()
        try:
            parts = urlsplit(origin)
            valid = (parts.scheme in ('http', 'https') and parts.hostname
                     and not parts.username and not parts.password
                     and not parts.path and not parts.query and not parts.fragment
                     and not any(c.isspace() or c in '*\\%?#@' for c in origin)
                     and not parts.netloc.endswith(':'))
            # Accessing port also rejects malformed/out-of-range ports.
            parts.port
        except ValueError:
            valid = False
        if not valid:
            raise ValueError('INVENTORY_ALLOWED_ORIGINS 必须是逗号分隔的完整 http(s) origin，不能包含路径、通配符或用户信息')
        origins.add(origin)
    return frozenset(origins)


def _external_public_url(value):
    if not value:
        return False
    try:
        parts = urlsplit(value)
        if parts.scheme != 'http':
            return True
        if parts.hostname == 'localhost':
            return False
        address = ipaddress.ip_address(parts.hostname)
        return not (address.is_private or address.is_loopback or address.is_link_local)
    except ValueError:
        # A DNS name (or invalid URL) is not evidence of a LAN-only deployment.
        return True


class _LocalProxyFix:
    """Trust one local proxy, never forwarded headers on a direct LAN request."""

    def __init__(self, app):
        self.app = app
        # Cloudflare preserves the routed Host, but X-Forwarded-Host may still
        # contain client input. Only use its overwritten protocol header.
        self.proxy = ProxyFix(app, x_for=0, x_proto=1, x_host=0, x_port=0, x_prefix=0)

    def __call__(self, environ, start_response):
        if environ.get('REMOTE_ADDR') in ('127.0.0.1', '::1'):
            return self.proxy(environ, start_response)
        return self.app(environ, start_response)


def configure_access(app):
    """Validate access settings before data initialization, then install proxy trust."""
    team = os.environ.get('INVENTORY_CF_ACCESS_TEAM_DOMAIN', '').strip()
    audience = os.environ.get('INVENTORY_CF_ACCESS_AUD', '').strip()
    if bool(team) != bool(audience):
        raise ValueError('INVENTORY_CF_ACCESS_TEAM_DOMAIN 和 INVENTORY_CF_ACCESS_AUD 必须同时设置')
    app.extensions['cf_access'] = AccessJWT(team, audience) if team else None
    app.config.update(
        TRUSTED_PROXY=os.environ.get('INVENTORY_TRUSTED_PROXY') == '1',
        ALLOWED_ORIGINS=_allowed_origins(os.environ.get('INVENTORY_ALLOWED_ORIGINS', '')),
        SESSION_COOKIE_SECURE=os.environ.get('INVENTORY_HTTPS') == '1',
        NO_AUTH=os.environ.get('INVENTORY_NO_AUTH') == '1',
    )
    external = (team or app.config['TRUSTED_PROXY'] or app.config['ALLOWED_ORIGINS']
                or app.config['SESSION_COOKIE_SECURE']
                or _external_public_url(os.environ.get('INVENTORY_PUBLIC_URL', '')))
    if app.config['NO_AUTH'] and external:
        raise ValueError('外网访问必须启用访问口令：请关闭 INVENTORY_NO_AUTH（设为 0 或取消设置）')
    if app.config['TRUSTED_PROXY']:
        app.wsgi_app = _LocalProxyFix(app.wsgi_app)


def waitress_options(app):
    # Waitress 3 strips forwarded headers by default. Leave them for the guarded
    # ProxyFix above only when explicitly enabled; do not trust them twice.
    return {'clear_untrusted_proxy_headers': not app.config['TRUSTED_PROXY']}
