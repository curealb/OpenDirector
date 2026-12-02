"""Stable identifiers for Agent runtimes shared across application layers."""

from typing import Literal

RuntimeId = Literal['default', 'opencode', 'codex', 'claude', 'jiuwenswarm', 'deepseek', 'pi', 'antigravity']

# Explicit opt-in shared by decision admission and runtime capability catalogs.
ASK_SUPPORTED_RUNTIMES = frozenset({'default', 'opencode', 'claude', 'codex', 'deepseek', 'pi'})


def supports_ask(runtime: str) -> bool:
    """Only runtimes with a verified pause/resume protocol may admit Ask mode."""
    return runtime in ASK_SUPPORTED_RUNTIMES
