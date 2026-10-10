"""Request-scoped Cloudflare Access authentication with bounded JWKS refreshes."""
import json
import math
import re
import threading
import time

import httpx
import jwt


class AccessJWT:
    """Verify assertions; never turn an Access assertion into a local session."""

    CACHE_SECONDS = 3600
    REFRESH_SECONDS = 60
    LEEWAY_SECONDS = 30
    MAX_JWKS_BYTES = 256 * 1024

    def __init__(self, team_domain, audience):
        # Only a team hostname is accepted, never a URL or a token-provided jku.
        if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.cloudflareaccess\.com', team_domain):
            raise ValueError('INVENTORY_CF_ACCESS_TEAM_DOMAIN 必须是 <team>.cloudflareaccess.com 主机名（不含 https:// 或路径）')
        self.issuer = f'https://{team_domain}'
        self.audience = audience
        self._keys = {}
        self._expires = 0
        self._next_refresh = 0
        self._lock = threading.Lock()

    def authenticates(self, assertion):
        if not assertion or len(assertion) > 16384:
            return False
        try:
            header = jwt.get_unverified_header(assertion)
            kid = header.get('kid')
            if header.get('alg') != 'RS256' or not isinstance(kid, str) or not 0 < len(kid) <= 256:
                return False
            key = self._key(kid)
            if key is None:
                return False
            claims = jwt.decode(assertion, key, algorithms=['RS256'],
                                audience=self.audience, issuer=self.issuer,
                                leeway=self.LEEWAY_SECONDS,
                                options={'require': ['exp', 'nbf', 'iss', 'aud']})
            return all(type(claims[name]) in (int, float) and math.isfinite(claims[name])
                       for name in ('exp', 'nbf'))
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError):
            # Invalid input is unauthenticated, with no token/claims in logs.
            return False

    def _key(self, kid):
        with self._lock:
            now = time.monotonic()
            if now < self._expires and kid in self._keys:
                return self._keys[kid]
            if now < self._next_refresh:
                return None
            # Includes failed fetches and unknown kids; concurrent requests share
            # one refresh budget, rather than one budget per attacker-chosen kid.
            self._next_refresh = now + self.REFRESH_SECONDS
            try:
                keys = self._fetch_keys()
            except (httpx.HTTPError, jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError):
                return None
            self._keys = keys
            self._expires = time.monotonic() + self.CACHE_SECONDS
            return keys.get(kid)

    def _fetch_keys(self):
        # No assertion, cookies, proxy credentials or redirects accompany JWKS.
        with httpx.stream('GET', self.issuer + '/cdn-cgi/access/certs',
                          timeout=5, trust_env=False, follow_redirects=False) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=16384):
                body.extend(chunk)
                if len(body) > self.MAX_JWKS_BYTES:
                    raise ValueError('JWKS too large')
        document = json.loads(body)
        entries = document.get('keys') if isinstance(document, dict) else None
        if not isinstance(entries, list) or not 0 < len(entries) <= 32:
            raise ValueError('Invalid JWKS keys')
        keys = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError('Invalid JWK')
            if (entry.get('kty') != 'RSA' or entry.get('use', 'sig') != 'sig'
                    or entry.get('alg', 'RS256') != 'RS256'):
                continue
            if 'd' in entry:
                raise ValueError('Expected a public JWK')
            kid = entry.get('kid')
            if not isinstance(kid, str) or not 0 < len(kid) <= 256 or kid in keys:
                raise ValueError('Invalid JWK kid')
            keys[kid] = jwt.PyJWK.from_dict(entry, algorithm='RS256').key
        if not keys:
            raise ValueError('No signing keys')
        return keys
