"""Stable identifiers for Agent runtimes shared across application layers."""

from typing import Literal

RuntimeId = Literal['default', 'opencode', 'codex', 'claude', 'jiuwenswarm', 'deepseek', 'pi', 'antigravity']

ASK_SUPPORTED_RUNTIMES = frozenset({'default', 'opencode', 'claude', 'codex', 'deepseek', 'pi'})
