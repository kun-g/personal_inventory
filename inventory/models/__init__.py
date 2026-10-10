"""Model boundary: implementations return text; domains own prompts and normalization."""
from pathlib import Path
from typing import Protocol


class VisionModel(Protocol):
    @property
    def name(self) -> str: ...

    def complete(self, images: list[Path], prompt: str, *, max_tokens: int) -> str: ...


def configured_model() -> VisionModel:
    from inventory.models.anthropic import AnthropicVisionModel
    return AnthropicVisionModel()
