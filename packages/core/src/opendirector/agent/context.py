"""Shared input contract for SDK, CLI and service-backed runtimes."""
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import JsonValue

from opendirector.agent.references import TurnReference
from opendirector.domain.agent_runtime import RuntimeId
from opendirector.infrastructure.local_projects import write_json

AgentEvent = dict[str, JsonValue]


@dataclass(kw_only=True)
class RunContext:
    runtime: RuntimeId
    project_id: UUID
    turn_id: UUID
    session: str
    directory: Path
    config: dict[str, JsonValue] | None
    messages: list[dict[str, JsonValue]]
    selected_skills: list[str]
    model_selections: dict[str, str | None] = field(default_factory=dict)
    turn_references: tuple[TurnReference, ...] = ()
    earlier_references: tuple[TurnReference, ...] = ()
    conversation_id: UUID | None = None
    thinking: str = 'auto'
    runtime_model: str | None = None
    skills: list[dict[str, str]] = field(default_factory=list)
    mode: Literal['auto', 'ask'] = 'auto'
    task_id: UUID | None = None
    task_stage: str = 'running'
    current_plan: dict[str, JsonValue] | None = None
    rebuild_native_context: bool = False
    # Model dispatch and fallback tool admission share this idempotent checkpoint.
    on_dispatched: Callable[[], Awaitable[None]] | None = field(default=None, repr=False, compare=False)
    # Changed editor versions acknowledged by business tools during this turn.
    edited_documents: dict[str, int] = field(default_factory=dict)

    def native_session_path(self) -> Path | None:
        if self.conversation_id is None:
            return None
        return self.directory / 'agent-runs' / f'{self.runtime}-sessions' / str(self.conversation_id)

    def native_session(self, selection: dict) -> dict | None:
        if self.rebuild_native_context:
            return None
        directory = self.native_session_path()
        if directory is None or not (directory / 'session.json').is_file():
            return None
        saved = json.loads((directory / 'session.json').read_text(encoding='utf-8'))
        if saved['selection'] == selection and saved['messages'] == len(self.messages) - 1:
            return saved
        return None

    def native_session_directory(self) -> Path | None:
        directory = self.native_session_path()
        if directory is None or not (directory / 'session.json').is_file():
            return None
        saved = json.loads((directory / 'session.json').read_text(encoding='utf-8'))
        if saved.get('directory'):
            path = Path(saved['directory'])
        elif saved.get('workTurnId'):
            try:
                turn_id = UUID(saved['workTurnId'])
            except (ValueError, TypeError):
                return None
            path = self.directory / 'agent-runs' / str(turn_id) / 'work'
        else:
            return None
        # A resumed engine may only use an existing turn workspace in this
        # project. Never follow an edited state file outside the project.
        if (not path.is_absolute() or path.name != 'work'
                or path.parent.parent != self.directory / 'agent-runs'
                or path.resolve() != path or not path.is_dir()):
            return None
        try:
            UUID(path.parent.name)
        except ValueError:
            return None
        return path

    def native_session_id(self, selection: dict) -> str | None:
        saved = self.native_session(selection)
        return saved['sessionId'] if saved else None

    def save_native_session(self, session_id: str, selection: dict, *, work_turn_id: UUID | None = None,
                            engine_directory: Path | None = None) -> None:
        directory = self.native_session_path()
        if directory is not None:
            directory.mkdir(parents=True, exist_ok=True)
            write_json(directory / 'session.json', {'sessionId': session_id, 'selection': selection,
                'messages': len(self.messages) + 1,
                'workTurnId': str(work_turn_id) if work_turn_id else None,
                **({'directory': str(engine_directory)} if engine_directory is not None else {})})
