"""Fixed command schemas, used by domain services and operations.apply.

Each concrete command declares accepted fields. Unknown transport metadata is
ignored by the command and its digest; the original is retained only to match
pre-pipeline receipts. Commands never accept SQL or an execution callback.
"""
from copy import deepcopy

from inventory.values import identifier


class Command:
    fields = frozenset()
    kind = None
    required_operation = True
    receipted = True
    conflict = '操作编号已用于其他修改'
    replay_status = 200
    uuid_target = False

    def __init__(self, payload, *, target=None):
        self._legacy_payload = deepcopy(payload)
        self.payload = {key: deepcopy(value) for key, value in payload.items()
                        if key in self.fields or key == 'operation_id'}
        self.target = target if target is not None else self.payload.get('id')
        if self.uuid_target:
            self.target = identifier(self.target)
            if 'id' in self.payload:
                self.payload['id'] = self.target

    def _canonical_payload(self):
        return {key: value for key, value in self.payload.items() if key != 'operation_id'}

    def _execute(self, ctx):
        raise NotImplementedError
