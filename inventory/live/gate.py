"""Per-session hint admission. Extra frames are dropped, never queued."""
import threading
import time

from inventory.errors import DomainError

INTERVAL_SECONDS = 2.0
SKIPPED_MESSAGE = '这一帧已跳过，请稍后再看'


class HintGate:
    def __init__(self, *, clock=None, interval=INTERVAL_SECONDS):
        self.interval = interval
        self.clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._sessions = {}

    def acquire(self, session_id):
        now = self.clock()
        with self._lock:
            state = self._sessions.setdefault(session_id, {'until': 0.0, 'busy': False, 'generation': 0})
            if state['busy'] or now < state['until']:
                raise DomainError('rate_limited', SKIPPED_MESSAGE)
            state['busy'] = True
            state['until'] = now + self.interval
            state['generation'] += 1
            return state['generation']

    def release(self, session_id, generation):
        with self._lock:
            state = self._sessions.get(session_id)
            if state and state['busy'] and state['generation'] == generation:
                state['busy'] = False
