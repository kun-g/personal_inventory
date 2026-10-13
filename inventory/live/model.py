"""Live hints use the existing Anthropic transport with a separate model setting."""
import os

from inventory.models.anthropic import AnthropicVisionModel

DEFAULT_MODEL = 'claude-sonnet-5-5'
MODEL_ENV = 'INVENTORY_LIVE_MODEL'
# Short enough that a stale frame is dropped instead of blocking the next one.
HINT_TIMEOUT_SECONDS = 8


def configured_live_model():
    chosen = os.environ.get(MODEL_ENV, '').strip() or DEFAULT_MODEL
    # Sonnet rejects thinking.type=disabled and requires between_tools.
    return AnthropicVisionModel(model=chosen, timeout=HINT_TIMEOUT_SECONDS,
                                 thinking={'type': 'between_tools'})
