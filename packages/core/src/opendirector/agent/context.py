"""Shared input contract for SDK, CLI and service-backed runtimes."""
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import JsonValue

from opendirector.agent.attachments import ImageAttachment
from opendirector.agent.references import TurnReference
from opendirector.domain.agent_runtime import RuntimeId, StructuredImageCapability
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
    automatic_image_selection: bool = False
    turn_references: tuple[TurnReference, ...] = ()
    earlier_references: tuple[TurnReference, ...] = ()
    conversation_id: UUID | None = None
    config_fingerprint: str | None = None
    image_capability: StructuredImageCapability | None = None
    image_attachments: tuple[ImageAttachment, ...] = ()
    observation_audit: list[dict] = field(default_factory=list)
    runtime_root: Path | None = None
    thinking: str = 'auto'
    runtime_model: str | None = None
    skills: list[dict[str, str]] = field(default_factory=list)
    mode: Literal['auto', 'ask'] = 'auto'
    task_id: UUID | None = None
    task_stage: str = 'running'
    current_plan: dict[str, JsonValue] | None = None
    rebuild_native_context: bool = False
    on_dispatched: Callable[[], Awaitable[None]] | None = field(default=None, repr=False, compare=False)
    # Changed editor versions acknowledged by business tools during this turn.
    edited_documents: dict[str, int] = field(default_factory=dict)

    def native_session_path(self) -> Path | None:
        if self.conversation_id is None:
            return None
        return self.directory / 'agent-runs' / f'{self.runtime}-sessions' / str(self.conversation_id)

    def work_directory(self, turn_id: UUID | None = None) -> Path:
        turn = turn_id or self.turn_id
        if self.runtime_root is None:
            return (self.directory / 'agent-runs' / str(turn) / 'work').resolve()
        return (self.runtime_root / str(self.project_id) / str(turn) / 'work').resolve()

    def legacy_work_directory(self, turn_id: UUID) -> Path:
        return (self.directory / 'agent-runs' / str(turn_id) / 'work').resolve()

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
            candidates = [Path(saved['directory'])]
        elif saved.get('workTurnId'):
            try:
                turn_id = UUID(saved['workTurnId'])
            except (ValueError, TypeError):
                return None
            candidates = [self.directory / 'agent-runs' / str(turn_id) / 'work']
            if self.runtime_root is not None:
                candidates.insert(0, self.runtime_root / str(self.project_id) / str(turn_id) / 'work')
        else:
            return None
        # A resumed engine may only use an existing turn workspace in this
        # project. Never follow an edited state file outside the project.
        roots = {self.directory / 'agent-runs'}
        if self.runtime_root is not None:
            roots.add(self.runtime_root / str(self.project_id))
        for path in candidates:
            if (not path.is_absolute() or path.name != 'work'
                    or path.parent.parent not in roots
                    or path.resolve() != path or not path.is_dir()):
                continue
            try:
                UUID(path.parent.name)
            except ValueError:
                continue
            return path
        return None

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
