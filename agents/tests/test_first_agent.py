"""
Tests for phase0_first_langgraph_agent/first_agent.py.

Same philosophy as test_raw_agent.py: no real model call needed. LangChain
ships a FakeMessagesListChatModel exactly for this — it replays a scripted
list of AIMessages instead of calling out to Anthropic, so we can drive the
whole graph (agent node, tools node, the conditional loop) end to end in a
test.
"""

import first_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.graph import END

# --- pure functions -----------------------------------------------------


def test_get_pod_status_tool_invoke():
    result = first_agent.get_pod_status.invoke({"pod_name": "cartservice-7f8b9c-xk2p9"})
    assert result["status"] == "CrashLoopBackOff"


def test_get_recent_events_tool_invoke():
    events = first_agent.get_recent_events.invoke({"namespace": "online-boutique"})
    assert any(e["reason"] == "OOMKilled" for e in events)


def test_should_continue_routes_to_tools_when_tool_calls_present():
    state = {
        "messages": [
            AIMessage(
                content="",
                tool_calls=[{"name": "get_pod_status", "args": {"pod_name": "x"}, "id": "1"}],
            )
        ]
    }
    assert first_agent.should_continue(state) == "tools"


def test_should_continue_routes_to_end_when_no_tool_calls():
    state = {"messages": [AIMessage(content="final answer")]}
    assert first_agent.should_continue(state) == END


# --- full graph run against a scripted fake model ------------------------


def test_full_graph_run_calls_tool_then_answers(monkeypatch):
    scripted = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "get_pod_status",
                    "args": {"pod_name": "cartservice-7f8b9c-xk2p9"},
                    "id": "call-1",
                }
            ],
        ),
        AIMessage(content="Root cause: OOMKilled."),
    ]
    fake_model = FakeMessagesListChatModel(responses=scripted)
    monkeypatch.setattr(first_agent, "model", fake_model)

    config = {"configurable": {"thread_id": "test-thread"}}
    result = first_agent.app.invoke(
        {"messages": [HumanMessage("Investigate cartservice-7f8b9c-xk2p9")]}, config
    )

    messages = result["messages"]
    tool_messages = [m for m in messages if isinstance(m, ToolMessage)]
    assert len(tool_messages) == 1
    assert "CrashLoopBackOff" in tool_messages[0].content

    final = messages[-1]
    assert final.content == "Root cause: OOMKilled."


def test_graph_state_persists_across_invocations_via_checkpointer(monkeypatch):
    """The whole point of moving to LangGraph in this exercise: state
    persists per thread_id without us managing a messages list by hand."""
    fake_model = FakeMessagesListChatModel(responses=[AIMessage(content="ack")])
    monkeypatch.setattr(first_agent, "model", fake_model)

    config = {"configurable": {"thread_id": "persistence-test"}}
    first_agent.app.invoke({"messages": [HumanMessage("first turn")]}, config)

    snapshot = first_agent.app.get_state(config)
    assert len(snapshot.values["messages"]) == 2  # human turn + ack
