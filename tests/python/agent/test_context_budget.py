import pytest

from opendirector.agent.budget import (
    BUDGET_ENV,
    DEFAULT_CONTEXT_BUDGET_BYTES,
    GATEWAY_REQUEST_LIMIT_BYTES,
    OUTPUT_RESERVE_BYTES,
    ContextBudgetError,
    context_budget_bytes,
    estimate_context,
    fit_context,
)
from opendirector.domain.projects import ProjectError


def turn(user: str, assistant: str) -> list[dict]:
    return [{'role': 'user', 'content': user}, {'role': 'assistant', 'content': assistant}]


def test_estimate_context_counts_utf8_bytes():
    estimate = estimate_context([{'role': 'user', 'content': '画布'}])
    assert estimate.bytes == len('[{"role": "user", "content": "画布"}]'.encode('utf-8'))
    assert estimate.tokens == estimate.bytes // 4


def test_fit_context_keeps_messages_when_they_fit():
    messages = turn('hello', 'world')
    selected, stats = fit_context(messages, budget=1000)
    assert selected == messages
    assert (stats['omittedTurns'], stats['reserve']) == (0, 0)


def test_fit_context_drops_the_oldest_complete_turn():
    messages = [*turn('a' * 3000, 'b' * 3000), {'role': 'user', 'content': 'c' * 3000}]
    selected, stats = fit_context(messages, budget=5000)
    assert len(selected) == 1
    assert selected[0]['role'] == 'user'
    assert selected[0]['content'] == 'Earlier 1 turn omitted to fit the context budget.\n' + 'c' * 3000
    assert stats['omittedTurns'] == 1


def test_fit_context_reserves_bytes_for_later_content():
    messages = [*turn('a' * 3000, 'b' * 3000), {'role': 'user', 'content': 'c' * 3000}]
    selected, stats = fit_context(messages, budget=3300, reserve=200)
    assert len(selected) == 1
    assert stats['reserve'] == 200


def test_fit_context_omits_the_note_when_only_the_last_message_fits():
    last = {'role': 'user', 'content': 'c' * 300}
    messages = [*turn('a' * 3000, 'b' * 3000), last]
    bare = estimate_context([last]).bytes
    selected, stats = fit_context(messages, budget=bare)
    assert selected == [last]
    assert stats['bytes'] == bare
    assert stats['omittedTurns'] == 1


def test_fit_context_omits_the_note_at_the_reserve_boundary():
    last = {'role': 'user', 'content': 'c' * 300}
    messages = [*turn('a' * 3000, 'b' * 3000), last]
    bare = estimate_context([last]).bytes
    selected, stats = fit_context(messages, budget=bare + 200, reserve=200)
    assert selected == [last]
    assert (stats['bytes'], stats['reserve'], stats['omittedTurns']) == (bare, 200, 1)


def test_fit_context_drops_the_oldest_turns_needed_to_fit():
    messages = [*turn('a' * 2000, 'b' * 2000), *turn('c' * 2000, 'd' * 2000),
                {'role': 'user', 'content': 'e' * 100}]
    selected, stats = fit_context(messages, budget=4500)
    assert stats['omittedTurns'] == 1
    assert selected[-1]['content'].startswith('Earlier 1 turn omitted')
    selected, stats = fit_context(messages, budget=2500)
    assert stats['omittedTurns'] == 2
    assert selected == [{'role': 'user', 'content':
                         'Earlier 2 turns omitted to fit the context budget.\n' + 'e' * 100}]


def test_fit_context_rejects_a_last_message_that_cannot_fit():
    with pytest.raises(ContextBudgetError) as failure:
        fit_context([{'role': 'user', 'content': 'x' * 3000}], budget=1000)
    assert failure.value.status == 413
    assert failure.value.code == 'context_budget_exceeded'
    assert 'KB' in str(failure.value)
    assert isinstance(failure.value, ProjectError)
    assert failure.value.stats['limit'] == 1000
    assert failure.value.stats['bytes'] > 1000
    assert '新建对话' in str(failure.value)
    assert '清理已归档对话' in str(failure.value)


def test_fit_context_reports_only_the_last_message_when_it_cannot_fit():
    messages = [*turn('a' * 2000, 'b' * 2000), {'role': 'user', 'content': 'x' * 3000}]
    last = estimate_context(messages[-1:])
    with pytest.raises(ContextBudgetError) as failure:
        fit_context(messages, budget=1000)
    assert failure.value.stats == {
        'bytes': last.bytes, 'tokensEstimate': last.tokens,
        'omittedTurns': 1, 'reserve': 0, 'limit': 1000,
    }


def test_context_budget_reads_the_environment(monkeypatch):
    ceiling = GATEWAY_REQUEST_LIMIT_BYTES - OUTPUT_RESERVE_BYTES
    monkeypatch.setenv(BUDGET_ENV, '4096')
    assert context_budget_bytes() == 4096
    monkeypatch.setenv(BUDGET_ENV, str(GATEWAY_REQUEST_LIMIT_BYTES))
    assert context_budget_bytes() == ceiling
    for value in ('not-a-number', '0', '-1'):
        monkeypatch.setenv(BUDGET_ENV, value)
        assert context_budget_bytes() == min(DEFAULT_CONTEXT_BUDGET_BYTES, ceiling)
