"""Input normalisation shared by every entry point."""
from datetime import datetime, timezone
import uuid
import re

from inventory.errors import DomainError


def now():
    return datetime.now(timezone.utc).isoformat()


def identifier(value):
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise DomainError('invalid', '记录编号无效') from None


def text(value, limit=200):
    if not isinstance(value, str) or len(value) > limit:
        raise DomainError('invalid', '文本格式不正确或过长')
    return value.strip()


def photo_id(value, *, message='照片编号无效'):
    """A content-addressed preview ID, shared by every inventory write command."""
    if not isinstance(value, str) or re.fullmatch(r'[0-9a-f]{64}\.preview\.jpg', value) is None:
        raise DomainError('invalid', message)
    return value
