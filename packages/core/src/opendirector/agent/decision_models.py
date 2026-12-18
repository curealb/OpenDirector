"""Structured decision inputs, answer normalization and plan context helpers."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from opendirector.domain.projects import ProjectError
from opendirector.domain.rule_facts import PROMPT_MAX_LENGTH

InteractionMode = Literal['auto', 'ask']

TaskStage = Literal[
    'running',
    'planning',
    'waiting_input',
    'answer_saved',
    'resuming',
    'waiting_confirmation',
    'executing',
    'waiting_jobs',
    'execution_failed',
    'completed',
    'interrupted',
    'status_unknown',
]

DecisionStatus = Literal[
    'waiting_input',
    'answer_saved',
    'resuming',
    'completed',
    'invalidated',
    'resume_failed',
    'status_unknown',
]

_RECOMMENDED_SUFFIX = re.compile(
    r'(?:\s*(?:（推荐）|\(推荐\)|\(Recommended\)|\[Recommended\]|【推荐】))+\s*$',
    re.IGNORECASE,
)


def strip_recommended_marker(label: str) -> str:
    return _RECOMMENDED_SUFFIX.sub('', label.strip()).strip()


def _require_non_blank(value: str) -> str:
    trimmed = value.strip()
    if not trimmed:
        raise ValueError('Field must not be blank.')
    return trimmed


class QuestionOptionModel(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(min_length=1, max_length=120, description='Stable option identifier within the question.')
    label: str = Field(min_length=1, max_length=200, description='Short option label without hardcoded recommendation badges.')
    impact: str = Field(min_length=1, max_length=500, description='One-sentence explanation of what changes if this option is chosen.')

    _non_blank = field_validator('id', 'impact')(_require_non_blank)

    @field_validator('label')
    @classmethod
    def _clean_label(cls, value: str) -> str:
        cleaned = strip_recommended_marker(value)
        if not cleaned:
            raise ValueError('Option label must not be blank.')
        return cleaned


class QuestionItemModel(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(min_length=1, max_length=120, description='Stable question identifier within the request.')
    question: str = Field(min_length=1, max_length=500, description='Question prompt shown to the user.')
    multiSelect: bool = Field(default=False, description='Whether the user may select multiple preset options.')
    required: bool = Field(default=True, description='Whether this question requires an answer before submission.')
    defaultOptionIds: list[str] = Field(default_factory=list, max_length=8, description='Explicit default option IDs for optional questions.')
    defaultText: str | None = Field(default=None, max_length=500, description='Explicit default custom answer for optional questions.')
    options: list[QuestionOptionModel] = Field(min_length=1, max_length=8, description='Options ordered from highest recommendation to lowest.')

    _non_blank = field_validator('id', 'question')(_require_non_blank)

    @model_validator(mode='after')
    def _validate_options(self) -> QuestionItemModel:
        option_ids = [option.id for option in self.options]
        if len(option_ids) != len(set(option_ids)):
            raise ValueError(f'Duplicate option IDs in question {self.id!r}.')
        if self.defaultOptionIds:
            if self.required:
                raise ValueError(f'Required question {self.id!r} cannot declare defaultOptionIds.')
            unknown = set(self.defaultOptionIds) - set(option_ids)
            if unknown:
                raise ValueError(f'Unknown defaultOptionIds in question {self.id!r}: {sorted(unknown)}.')
            if not self.multiSelect and len(self.defaultOptionIds) > 1:
                raise ValueError(f'Single-select question {self.id!r} cannot have multiple defaultOptionIds.')
            if len(self.defaultOptionIds) != len(set(self.defaultOptionIds)):
                raise ValueError(f'Duplicate defaultOptionIds in question {self.id!r}.')
        if self.defaultText is not None:
            if self.required:
                raise ValueError(f'Required question {self.id!r} cannot declare defaultText.')
            if not self.defaultText.strip():
                raise ValueError(f'defaultText in question {self.id!r} must not be blank.')
            if self.defaultOptionIds:
                raise ValueError(f'Question {self.id!r} cannot mix defaultText and defaultOptionIds.')
        return self


class PlanStepInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    content: str = Field(min_length=1, max_length=1000)
    kind: Literal['write', 'read', 'inspection']

    _non_blank = field_validator('content')(_require_non_blank)


PlanStep = PlanStepInput | Annotated[str, Field(min_length=1, max_length=1000), AfterValidator(_require_non_blank)]


class PlanDraftInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    summary: str = Field(min_length=1, max_length=PROMPT_MAX_LENGTH, description='Versioned plan summary or Markdown content.')
    steps: list[PlanStep] = Field(
        default_factory=list, max_length=50, description='Ordered steps. A string denotes a write step.'
    )

    _non_blank = field_validator('summary')(_require_non_blank)


class AskUserInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    questions: list[QuestionItemModel] = Field(min_length=1, max_length=4, description='1 to 4 questions in this decision group.')
    stage: str = Field(default='planning', min_length=1, max_length=80, description='Logical task stage.')
    plan: PlanDraftInput | str | None = Field(default=None, description='Optional current plan summary or structured plan draft.')

    _non_blank = field_validator('stage')(_require_non_blank)

    @field_validator('plan')
    @classmethod
    def _non_blank_plan(cls, value: PlanDraftInput | str | None) -> PlanDraftInput | str | None:
        return _require_non_blank(value) if isinstance(value, str) else value

    @model_validator(mode='after')
    def _unique_question_ids(self) -> AskUserInput:
        ids = [item.id for item in self.questions]
        if len(ids) != len(set(ids)):
            raise ValueError('Question IDs in ask_user must be unique.')
        return self


class UpdatePlanInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    summary: str = Field(min_length=1, max_length=PROMPT_MAX_LENGTH, description='Complete updated plan summary or Markdown body.')
    steps: list[PlanStep] = Field(
        default_factory=list, max_length=50, description='Ordered steps. A string denotes a write step.'
    )
    planOnly: bool | None = Field(default=None, description='Whether the user requested planning only without execution.')

    _non_blank = field_validator('summary')(_require_non_blank)


class CompleteStepInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    stepId: str = Field(min_length=1, max_length=120, description='Plan step ID such as step-1.')
    summary: str = Field(min_length=1, max_length=2000, description='Concise verified outcome of this read or inspection step.')

    _non_blank = field_validator('stepId', 'summary')(_require_non_blank)


class AnswerItemInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    questionId: str = Field(min_length=1, max_length=120)
    source: Literal['options', 'custom', 'default']
    selectedOptionIds: list[str] = Field(default_factory=list, max_length=8)
    customText: str | None = Field(default=None, max_length=PROMPT_MAX_LENGTH)


class DecisionAnswerSubmit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    answers: list[AnswerItemInput] = Field(min_length=1, max_length=4)


class PlanConfirmInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    planRevision: int = Field(ge=1)


class PlanAdjustInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    planRevision: int = Field(ge=1)
    expectedTurnId: UUID | None = Field(
        default=None, description='Current planning or answer continuation turn for an explicit step selection.',
    )
    prompt: str | None = Field(default=None, max_length=PROMPT_MAX_LENGTH)
    steps: list[PlanStep] | None = Field(
        default=None, max_length=50, description='Ordered steps. A string denotes a write step.',
    )
    retainStepIds: list[Annotated[str, Field(min_length=1, max_length=120)]] | None = Field(
        default=None, max_length=50,
        description='IDs of unaffected executed steps in planRevision. An empty list starts fresh.',
    )


_PLAN_STEP_LINE = re.compile(r'(?P<marker>[-*+]|\d+[.)、])(?P<gap>\s+)(?P<content>.+)')


def extract_plan_steps(text: str) -> list[str]:
    steps: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line == '[opendirector-replies]: #':
            continue
        match = _PLAN_STEP_LINE.fullmatch(line)
        if match:
            step = match['content'].strip()
            if step and len(step) <= 500:
                steps.append(step)
        if len(steps) >= 20:
            break
    if not steps and text.strip():
        first_line = text.strip().splitlines()[0].strip()
        if first_line:
            steps.append(first_line[:500])
    return steps


def _build_default_answer(question: dict, options_by_id: dict[str, dict]) -> dict:
    default_ids = question.get('defaultOptionIds') or []
    default_text = question.get('defaultText')
    labels = [options_by_id[opt_id]['label'] for opt_id in default_ids if opt_id in options_by_id]
    return {
        'questionId': question['id'],
        'source': 'default',
        'selectedOptionIds': list(default_ids),
        'selectedLabels': labels,
        'customText': default_text,
        'displayText': default_text if default_text else '、'.join(labels),
    }


def normalize_answers(questions: list[dict], submitted: list[AnswerItemInput]) -> tuple[list[dict], str]:
    by_id = {q['id']: q for q in questions}
    seen: set[str] = set()
    normalized_by_id: dict[str, dict] = {}

    for item in submitted:
        if item.questionId in seen:
            raise ProjectError('同一题目不能重复提交多份答案。', 422, code='decision_answer_invalid')
        seen.add(item.questionId)
        question = by_id.get(item.questionId)
        if question is None:
            raise ProjectError(f'未知题目标识：{item.questionId}。', 422, code='decision_answer_invalid')
        options_by_id = {opt['id']: opt for opt in question['options']}
        if item.source == 'custom':
            custom = (item.customText or '').strip()
            if not custom:
                raise ProjectError('自定义回答不能为空。', 422, code='decision_answer_invalid')
            if item.selectedOptionIds:
                raise ProjectError('输入自定义回答后不能同时提交预设选项。', 422, code='decision_answer_invalid')
            normalized_by_id[item.questionId] = {
                'questionId': item.questionId,
                'source': 'custom',
                'selectedOptionIds': [],
                'selectedLabels': [],
                'customText': custom,
                'displayText': custom,
            }
        elif item.source == 'options':
            if item.customText is not None and item.customText.strip():
                raise ProjectError('选择预设选项时不能同时混入自定义文本。', 422, code='decision_answer_invalid')
            if not item.selectedOptionIds:
                raise ProjectError('请至少选择一个选项，或直接输入自定义内容。', 422, code='decision_answer_invalid')
            if not question.get('multiSelect', False) and len(item.selectedOptionIds) > 1:
                raise ProjectError('单选题只能选择一个预设选项。', 422, code='decision_answer_invalid')
            ordered_ids: list[str] = []
            for opt_id in item.selectedOptionIds:
                if opt_id not in options_by_id:
                    raise ProjectError(f'选项标识无效：{opt_id}。', 422, code='decision_answer_invalid')
                if opt_id not in ordered_ids:
                    ordered_ids.append(opt_id)
            labels = [options_by_id[opt_id]['label'] for opt_id in ordered_ids]
            normalized_by_id[item.questionId] = {
                'questionId': item.questionId,
                'source': 'options',
                'selectedOptionIds': ordered_ids,
                'selectedLabels': labels,
                'customText': None,
                'displayText': '、'.join(labels),
            }
        elif item.source == 'default':
            if item.selectedOptionIds or (item.customText is not None and item.customText.strip()):
                raise ProjectError('使用默认值时不能同时提交预设选项或自定义文本。', 422, code='decision_answer_invalid')
            if question.get('required', True):
                raise ProjectError('必答题不能使用默认值跳过。', 422, code='decision_answer_invalid')
            if not (question.get('defaultOptionIds') or question.get('defaultText')):
                raise ProjectError('该题目没有设置默认值，不能使用默认值跳过。', 422, code='decision_answer_invalid')
            normalized_by_id[item.questionId] = _build_default_answer(question, options_by_id)

    ordered_answers: list[dict] = []
    for q in questions:
        qid = q['id']
        if qid in normalized_by_id:
            ordered_answers.append(normalized_by_id[qid])
        elif not q.get('required', True) and (q.get('defaultOptionIds') or q.get('defaultText')):
            ordered_answers.append(_build_default_answer(q, {opt['id']: opt for opt in q['options']}))
        else:
            raise ProjectError(f'请先回答题目：{q["question"]}', 422, code='decision_answer_invalid')

    canonical = [
        {
            'questionId': ans['questionId'],
            'source': ans['source'],
            'selectedOptionIds': ans['selectedOptionIds'],
            'customText': ans['customText'],
        }
        for ans in ordered_answers
    ]
    encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return ordered_answers, 'sha256:' + hashlib.sha256(encoded).hexdigest()


def capture_related_versions(snapshot_dict: dict, task: dict) -> list[dict]:
    """Capture explicit plan and asset versions. Every referenced asset must be available."""
    versions: list[dict] = [{
        'objectType': 'plan',
        'id': str(task['taskId']),
        'revision': int(task.get('planRevision', 0)),
        'fingerprint': None,
    }]
    assets_by_id = {str(item['id']): item for item in snapshot_dict.get('assets', [])}
    for asset_id in dict.fromkeys(map(str, task.get('referencedAssetIds', []))):
        asset = assets_by_id.get(asset_id)
        if asset is None or asset.get('trashedAt'):
            raise ProjectError('该问题已失效。请查看当前任务状态后再继续。', 409, code='decision_version_invalidated')
        versions.append({
            'objectType': 'asset',
            'id': asset_id,
            'revision': int(asset['revision']),
            'fingerprint': asset.get('fingerprint'),
        })
    return versions


def related_versions_valid(snapshot_dict: dict, task: dict | None, decision: dict) -> bool:
    """Verify explicit dependency versions. Unrelated canvas dragging never invalidates a question."""
    if task is None:
        return False
    assets_by_id = {
        str(item['id']): item
        for item in snapshot_dict.get('assets', [])
        if not item.get('trashedAt')
    }
    unversioned_asset_ids = set(map(str, task.get('referencedAssetIds', [])))
    for entry in decision.get('relatedVersions', []):
        kind = entry['objectType']
        expected_rev = entry.get('revision')
        if kind == 'plan':
            if str(task['taskId']) != str(entry['id']) or int(task.get('planRevision', 0)) != int(expected_rev or 0):
                return False
        elif kind == 'asset':
            asset_id = str(entry['id'])
            target = assets_by_id.get(asset_id)
            if target is None:
                return False
            if expected_rev is not None and int(target['revision']) != int(expected_rev):
                return False
            if entry.get('fingerprint') and target.get('fingerprint') != entry['fingerprint']:
                return False
            unversioned_asset_ids.discard(asset_id)
    return not unversioned_asset_ids


def build_continuation_prompt_block(task: dict, decision: dict) -> str:
    """Build the authoritative latest context block when resuming after user answers ask_user."""
    question_map = {q['id']: q for q in decision.get('questions', [])}
    formatted_answers = []
    for ans in decision.get('answers') or []:
        q = question_map.get(ans['questionId'], {})
        options_map = {opt['id']: opt for opt in q.get('options', [])}
        chosen_impacts = [
            options_map[oid]['impact']
            for oid in ans.get('selectedOptionIds', [])
            if oid in options_map
        ]
        formatted_answers.append({
            'questionId': ans['questionId'],
            'question': q.get('question', ans['questionId']),
            'answerSource': ans['source'],
            'selectedOptionIds': ans.get('selectedOptionIds', []),
            'selectedLabels': ans.get('selectedLabels', []),
            'selectedImpacts': chosen_impacts,
            'customText': ans.get('customText'),
            'effectiveAnswer': ans.get('customText') if ans['source'] == 'custom' else ans.get('displayText'),
        })

    payload = {
        'type': 'ask_user_answer_continuation',
        'taskId': task['taskId'],
        'requestId': decision['requestId'],
        'continuationId': decision['continuationId'],
        'mode': task.get('mode', 'ask'),
        'currentPlanRevision': task.get('planRevision', 0),
        'currentPlan': task.get('plan'),
        'acceptedReceipts': task.get('acceptedReceipts', []),
        'answers': formatted_answers,
    }
    return (
        'OpenDirector user decision response (authoritative checkpoint):\n'
        + json.dumps(payload, ensure_ascii=False, indent=2)
        + '\n\nInstructions for this continuation segment:\n'
        '1. You MUST incorporate every `effectiveAnswer` above into the updated plan. '
        'When `answerSource` is `"custom"`, `customText` is a first-class requirement: adopt its exact values and instructions verbatim '
        '(for example, exact duration such as 12 秒 and shot instructions such as 最后留 3 秒空镜) and NEVER map or round it to a preset option.\n'
        '2. Do NOT repeat any operation with an applied, accepted, or noop receipt.\n'
        '3. This segment is in the planning stage (`waiting_confirmation`). Save the updated plan by running '
        '`opendirector plan save --summary "<updated plan summary reflecting the exact answer>" --step "<step 1>" --step "<step 2>"` '
        'or use `opendirector plan save --file updated_plan.json` for steps with explicit kinds. '
        'In JSON, each step can be {"content": "...", "kind": "write|read|inspection"}. '
        'Use write for project changes or generation, read for OpenDirector queries, and inspection for native file/media checks. '
        'A plain string denotes a write step. Because the UI renders the saved plan card (summary and steps) directly below your reply, '
        'reply with only 1 to 3 brief sentences on key creative choices or trade-offs without repeating the numbered step list in Markdown, '
        'and END THIS TURN IMMEDIATELY to wait for the user to confirm execution. '
        'Do NOT execute project mutation commands (`canvas`, `asset`, `video`, `generation`) in this segment.'
    )


def build_execution_prompt_block(task: dict) -> str:
    """Render the approved execution checkpoint, including any stored step operation IDs.

    The caller must claim execution and populate step operation IDs first;
    rendering this context does not grant permission or derive write identity.
    """
    plan = task.get('plan') or {}
    payload = {
        'type': 'plan_execution_confirmation',
        'taskId': task['taskId'],
        'confirmedPlanRevision': task.get('confirmedPlanRevision'),
        'executionContinuationId': task.get('executionContinuationId'),
        'stepOperationIds': {
            step['id']: step['operationId']
            for step in plan.get('steps', []) if step.get('operationId')
        },
        'plan': plan,
        'acceptedReceipts': task.get('acceptedReceipts', []),
    }
    return (
        'OpenDirector confirmed plan execution (authoritative checkpoint):\n'
        + json.dumps(payload, ensure_ascii=False, indent=2)
        + '\n\nInstructions for this execution segment:\n'
        '1. The user has explicitly confirmed Plan Revision '
        f"{task.get('confirmedPlanRevision')}. Project write operations are now unlocked.\n"
        '2. Inspect `acceptedReceipts` and step status first. Skip completed steps and do not repeat an operation with an applied, accepted, noop, or verified receipt.\n'
        '3. Execute the confirmed plan faithfully, including every custom answer in `plan.summary`. '
        'Use the corresponding `stepOperationIds` value as the global `--operation-id` for each step’s final OpenDirector command '
        '(including read/query commands such as `project show` or `query`). '
        'For an inspection step that uses native file/media tools, record its outcome with '
        '`opendirector --operation-id <stepOperationId> plan complete-step --step <step-id> --summary "<verified outcome>"`. '
        'Every other independent write needs its own operation ID. Reuse an ID only to retry the same write with the same input. '
        'Report any incomplete steps and summarize the actual results.'
    )
