"""
Tests for phase0_raw_tool_calling/raw_agent.py.

The point of these tests: raw_agent.main() should never need a real network
call to be verified. We mock client.messages.create() with a scripted
sequence of responses and assert the loop drives itself to the right final
answer, calling the right tools along the way.
"""

import json
from types import SimpleNamespace
from unittest.mock import patch

import raw_agent


def _text_block(text):
    return SimpleNamespace(type="text", text=text)


def _tool_use_block(name, tool_input, block_id):
    return SimpleNamespace(type="tool_use", name=name, input=tool_input, id=block_id)


def _response(content, stop_reason):
    return SimpleNamespace(content=content, stop_reason=stop_reason)


# --- pure functions -----------------------------------------------------


def test_get_pod_status_known_pod():
    result = raw_agent.get_pod_status("cartservice-7f8b9c-xk2p9")
    assert result["status"] == "CrashLoopBackOff"
    assert result["namespace"] == "online-boutique"


def test_get_pod_status_unknown_pod():
    result = raw_agent.get_pod_status("does-not-exist")
    assert "error" in result


def test_get_recent_events_returns_oomkilled():
    events = raw_agent.get_recent_events("online-boutique")
    reasons = [e["reason"] for e in events]
    assert "OOMKilled" in reasons


def test_run_tool_dispatches_by_name():
    result = raw_agent.run_tool("get_pod_status", {"pod_name": "cartservice-7f8b9c-xk2p9"})
    assert result["status"] == "CrashLoopBackOff"


# --- the loop itself, with a scripted fake model -------------------------


def test_main_loop_calls_both_tools_then_returns_final_answer(capsys):
    scripted_responses = [
        _response(
            [_tool_use_block("get_pod_status", {"pod_name": "cartservice-7f8b9c-xk2p9"}, "t1")],
            stop_reason="tool_use",
        ),
        _response(
            [_tool_use_block("get_recent_events", {"namespace": "online-boutique"}, "t2")],
            stop_reason="tool_use",
        ),
        _response(
            [_text_block("Root cause: the cartservice container is being OOMKilled.")],
            stop_reason="end_turn",
        ),
    ]

    with patch.object(
        raw_agent.client.messages, "create", side_effect=scripted_responses
    ) as mock_create:
        raw_agent.main()

    assert mock_create.call_count == 3
    printed = capsys.readouterr().out
    assert "get_pod_status" in printed
    assert "get_recent_events" in printed
    assert "OOMKilled" in printed


def test_main_loop_sends_tool_results_back_with_matching_id():
    """
    `raw_agent.messages` is one mutable list appended to on every turn, and
    `client.messages.create(messages=messages)` always passes that same
    object by reference. Mock.call_args_list keeps a reference, not a
    snapshot — inspecting it after the fact shows the *final* state of the
    list for every recorded call, not what it looked like at call time. We
    deep-copy on each call to actually capture the intermediate state, which
    is the whole reason this test exists: it's the same bug someone would
    hit trying to debug this loop by inspecting call history after a run.
    """
    import copy

    scripted_responses = [
        _response(
            [
                _tool_use_block(
                    "get_pod_status", {"pod_name": "cartservice-7f8b9c-xk2p9"}, "call-abc"
                )
            ],
            stop_reason="tool_use",
        ),
        _response([_text_block("done")], stop_reason="end_turn"),
    ]
    call_snapshots = []

    def fake_create(**kwargs):
        call_snapshots.append(copy.deepcopy(kwargs["messages"]))
        return scripted_responses[len(call_snapshots) - 1]

    with patch.object(raw_agent.client.messages, "create", side_effect=fake_create):
        raw_agent.main()

    # At the moment of the *second* create() call, messages should be
    # [user_initial, assistant_tool_use, user_tool_result] — the tool
    # result generated from the first call, keyed to that call's tool_use_id.
    second_call_messages = call_snapshots[1]
    tool_result_msg = second_call_messages[-1]
    assert tool_result_msg["role"] == "user"
    tool_result_block = tool_result_msg["content"][0]
    assert tool_result_block["tool_use_id"] == "call-abc"
    assert json.loads(tool_result_block["content"])["status"] == "CrashLoopBackOff"
