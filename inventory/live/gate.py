"""Per-client hint admission. Extra frames are dropped, never queued.

The allowance key is the client address. A browser that drops the session
cookie must not get a new allowance, or a new table row, on every frame.
A loopback peer is the local proxy: only then is CF-Connecting-IP the client.
X-Forwarded-For is never a rate-limit identity.
"""
import ipaddress
import threading
import time

from inventory.errors import DomainError

INTERVAL_SECONDS = 2.0
SKIPPED_MESSAGE = '这一帧已跳过，请稍后再看'
UNKNOWN_CLIENT = 'local'


def client_rate_key(remote_addr, headers=None):
    """Stable limiter identity. Session cookies are not part of it."""
    peer = remote_addr if isinstance(remote_addr, str) else ''
    if _loopback(peer) and headers is not None:
        forwarded = _single_ip(_header(headers, 'CF-Connecting-IP'))
        if forwarded:
            return forwarded
    if peer:
        return peer
    return UNKNOWN_CLIENT


def _header(headers, name):
    getter = getattr(headers, 'get', None)
    if getter is None:
        return ''
    value = getter(name)
    return value if isinstance(value, str) else ''


def _loopback(value):
    try:
        return ipaddress.ip_address(value.split('%', 1)[0]).is_loopback
    except ValueError:
        return False


def _single_ip(value):
    """One IP, not a forwarded list. Commas and spaces are rejected."""
    if not isinstance(value, str):
        return ''
    value = value.strip()
    if not value or any(character.isspace() or character in ',;' for character in value):
        return ''
    try:
        return str(ipaddress.ip_address(value.split('%', 1)[0]))
    except ValueError:
        return ''


class HintGate:
    def __init__(self, *, clock=None, interval=INTERVAL_SECONDS):
        self.interval = interval
        self.clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._sessions = {}
        self._generation = 0

    def acquire(self, client_key):
        now = self.clock()
        with self._lock:
            self._prune(now)
            state = self._sessions.setdefault(client_key, {'until': 0.0, 'busy': False, 'generation': 0})
            if state['busy'] or now < state['until']:
                raise DomainError('rate_limited', SKIPPED_MESSAGE)
            state['busy'] = True
            state['until'] = now + self.interval
            # A recycled address must not reuse a generation a late release still holds.
            self._generation += 1
            state['generation'] = self._generation
            return state['generation']

    def release(self, client_key, generation):
        now = self.clock()
        with self._lock:
            state = self._sessions.get(client_key)
            if state and state['busy'] and state['generation'] == generation:
                state['busy'] = False
            self._prune(now)

    def _prune(self, now):
        stale = [key for key, state in self._sessions.items() if not state['busy'] and state['until'] <= now]
        for key in stale:
            del self._sessions[key]
