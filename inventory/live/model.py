"""Live hints use the existing Anthropic transport with their own fast model."""
import os

from inventory.models.anthropic import AnthropicVisionModel

DEFAULT_MODEL = 'claude-haiku-5-5'
MODEL_ENV = 'INVENTORY_LIVE_MODEL'
# Short enough that a stale frame is dropped instead of blocking the next one.
HINT_TIMEOUT_SECONDS = 8


def configured_live_model():
    chosen = os.environ.get(MODEL_ENV, '').strip() or DEFAULT_MODEL
    # Haiku otherwise spends the whole 400-token budget on thinking and returns no text.
    return AnthropicVisionModel(model=chosen, timeout=HINT_TIMEOUT_SECONDS,
                                 thinking={'type': 'disabled'})
