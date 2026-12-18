"""Stable identifiers for Agent runtimes shared across application layers."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

RuntimeId = Literal['default', 'opencode', 'codex', 'claude', 'jiuwenswarm', 'deepseek', 'pi', 'antigravity', 'workbuddy']

ASK_SUPPORTED_RUNTIMES = frozenset({'default', 'opencode', 'claude', 'codex', 'deepseek', 'pi'})
IMAGE_PROMPT_HARNESSES = frozenset({'codex', 'claude'})


class AssistantModel(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    runtime: RuntimeId = Field(description='Agent runtime that runs the selected model.')
    modelId: UUID | None = Field(default=None, description='Identifier of the saved model configuration, if selected.')
    runtimeModel: str | None = Field(default=None, max_length=200, description='Model name recognized by the selected runtime.')
    thinking: Literal['auto', 'low', 'medium', 'high'] = Field(
        default='auto', description='Reasoning effort requested from the runtime. Use auto for its default.')


def supports_ask(runtime: str) -> bool:
    """Only runtimes with a verified pause/resume protocol may admit Ask mode."""
    return runtime in ASK_SUPPORTED_RUNTIMES
