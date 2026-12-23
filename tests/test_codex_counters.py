"""Codex sessions fill the same counters as Claude sessions."""

from __future__ import annotations

from pathlib import Path

import pytest

from llmwiki import convert
from llmwiki.adapters.codex_cli import CodexCliAdapter


def _item(**payload):
    return {"type": "response_item", "timestamp": "2026-04-09T10:00:00Z", "payload": payload}


def _message(role, *texts):
    kind = "input_text" if role == "user" else "output_text"
    return _item(type="message", role=role, content=[{"type": kind, "text": t} for t in texts])


def _tokens(output, **extra):
    total = {"input_tokens": 1000, "cached_input_tokens": 700, "output_tokens": output, **extra}
    return {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": total}}}


def _normalize(*records):
    return CodexCliAdapter().normalize_records(list(records))


def test_each_tool_call_kind_counts_by_name():
    records = _normalize(
        _item(type="custom_tool_call", name="exec", input="echo secret-value"),
        _item(type="custom_tool_call_output", output="secret-value"),
        _item(type="function_call", name="wait", arguments='{"key": "secret-value"}'),
        _item(type="local_shell_call"),
    )
    assert convert.count_tool_calls(records) == 3
    assert convert.compute_tool_counts(records) == {"exec": 1, "shell": 1, "wait": 1}
    assert "secret-value" not in str(records)


def test_token_totals_are_the_last_cumulative_count():
    records = _normalize(
        _message("assistant", "first"),
        _tokens(10),
        _message("assistant", "second"),
        _tokens(25, cache_write_input_tokens=100),
        {"type": "event_msg", "payload": {"type": "token_count", "info": None}},
    )
    assert convert.compute_token_totals(records) == {
        "input": 200, "cache_creation": 100, "cache_read": 700, "output": 25}


def test_injected_context_is_no_user_message():
    records = _normalize(
        _message("user", "# AGENTS.md instructions for /work\n\n<INSTRUCTIONS>rules</INSTRUCTIONS>", "<environment_context>x</environment_context>"),
        _message("user", "<environment_context>y</environment_context>", "Fix the parser"),
        _message("assistant", "Done"),
    )
    assert convert.count_user_messages(records) == 1
    assert [r["message"]["content"] for r in records if r["type"] == "user"] == ["Fix the parser"]


def test_token_count_without_an_answer_is_ignored():
    assert _normalize(_message("user", "hello"), _tokens(5))[-1]["type"] == "user"


def test_frontmatter_holds_the_counters():
    records = _normalize(_message("user", "Fix it"), _item(type="function_call", name="wait"),
                         _message("assistant", "Done"), _tokens(25))
    page = convert.render_session_markdown(
        records, Path("rollout-x.jsonl"), "demo", convert.Redactor({}), {}, False, "codex_cli")[0]
    assert "\nuser_messages: 1\n" in page
    assert "\ntool_calls: 1\n" in page
    assert '"output": 25' in page


@pytest.mark.parametrize(("text", "typed"), [
    ("<environment_context>a</environment_context>\n\nFix the parser", "Fix the parser"),
    ("<hook_prompt id='1'>a</hook_prompt><turn_aborted>b</turn_aborted>\nGo on", "Go on"),
    ("# AGENTS.md instructions are stale, please rewrite", "# AGENTS.md instructions are stale, please rewrite"),
    ("# AGENTS.md instructions are wrong\nat </INSTRUCTIONS> x", "# AGENTS.md instructions are wrong\nat </INSTRUCTIONS> x"),
    ("<system_instruction>a</system_instruction>Go", "Go"),
    ("<environment_context> is not closed", "<environment_context> is not closed"),
])
def test_typed_text_next_to_injected_context_stays(text, typed):
    assert [r["message"]["content"] for r in _normalize(_message("user", text))] == [typed]


@pytest.mark.parametrize("payload", [
    None, [], "x", {"type": []}, {"type": {}}, {"type": "token_count", "info": []}, {"type": "token_count", "info": {"total_token_usage": [1]}},
    {"type": "token_count", "info": {"total_token_usage": {"input_tokens": "n/a", "output_tokens": float("inf")}}},
])
def test_malformed_events_do_not_stop_the_sync(payload):
    records = _normalize(_message("assistant", "Done"), {"type": "event_msg", "payload": payload},
                         {"type": "response_item", "payload": payload})
    assert set(convert.compute_token_totals(records).values()) == {0}


@pytest.mark.parametrize("name", [{"a": 1}, 7, "x\n---\nevil: 1", ""])
def test_a_malformed_tool_name_is_replaced(name):
    assert convert.compute_tool_counts(_normalize(_item(type="function_call", name=name))) == {"unknown_tool": 1}


def test_a_forked_session_counts_only_its_own_records():
    history = [_message("user", "Parent task"), _item(type="function_call", name="wait")]
    own = [_message("user", "Child task"), _item(type="function_call", name="exec")]
    meta = {"type": "session_meta", "payload": {"id": "child", "subagent_history_start_ordinal": 3}}
    parent_meta = {"type": "session_meta", "payload": {"id": "parent"}}
    records = [{**r, "ordinal": n} for n, r in enumerate([meta, parent_meta, *history, *own])]
    records[3]["ordinal"], records[4]["ordinal"] = 2, 3
    normalized = _normalize(*records)
    assert convert.count_user_messages(normalized) == 1
    assert convert.compute_tool_counts(normalized) == {"exec": 1}
