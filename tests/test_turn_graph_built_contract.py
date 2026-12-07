"""Regression tests pinning the REAL langchain invocation surface (Unit E2E-U1).

The old test doubles (``async def invoke`` on the bound models, a private
``_extract_content`` method on the adapter doubles) validated a FAKE contract
and kept 608 tests green while the built path was 100% dead:

  * DEF-1: ``llm_node`` did ``await bound.invoke(messages)`` -- on the real
    langchain surface (ChatOpenAI.bind_tools(...) returns a RunnableBinding)
    ``invoke`` is SYNC and returns a bare AIMessage; awaiting it raises
    TypeError, which llm_node's error path swallowed into an empty turn.
  * DEF-2: ``llm_node`` called ``adapter._extract_content(response)`` -- a
    private attribute that does not exist on the real LLMAdapter.
  * DEF-2b: ``LLMAdapter.complete`` did ``await self._model.invoke(...)`` --
    the same sync/async bug.
  * NOTE: the emitter fired a narration frame even for empty narration.

These tests wire REAL langchain objects (langchain_core fake chat models are
real Runnables: sync ``invoke`` returning a message, async ``ainvoke``) through
the REAL LLMAdapter into turn_graph.llm_node. Every test here goes RED if the
harness reverts to ``await ...invoke(...)``: the fake's sync invoke returns a
bare AIMessage, so awaiting it raises TypeError and the graph falls into the
silent error path the assertions reject.

No network, no engine, no pytest-asyncio (asyncio.run, repo convention).
ASCII-only (grep -qP '[^\\x00-\\xFF]').
"""

from __future__ import annotations

import asyncio

from langchain_core.language_models.fake_chat_models import FakeListChatModel

from backend.harness import turn_graph as tg
from backend.harness.llm_adapter import LLMAdapter


class _BindableFakeChatModel(FakeListChatModel):
    """A real langchain chat-model fake whose bind_tools returns self.

    The fake's base bind_tools raises NotImplementedError, so the binding hop
    (real: ChatOpenAI.bind_tools -> RunnableBinding) is stubbed -- but the
    invocation surface stays REAL: this object is a genuine langchain Runnable
    whose ``invoke`` is sync (returns an AIMessage) and whose ``ainvoke`` is
    the async surface. Awaiting ``invoke`` on it raises TypeError, exactly like
    the real ChatOpenAI binding.
    """

    def bind_tools(self, tools, **kwargs):
        return self


class _FailingFakeChatModel(_BindableFakeChatModel):
    """A real-Runnable fake whose ASYNC surface raises (E2E-U2 / DEF-3).

    Extends ``_BindableFakeChatModel`` (bind_tools -> self) but overrides
    ``ainvoke`` -- the real async surface llm_node awaits -- to raise. This is a
    genuine langchain Runnable failing on the real surface, so the failure
    travels through the REAL LLMAdapter into the REAL compiled graph exactly
    like a live endpoint failure would (no fake-contract illusion).
    """

    async def ainvoke(self, messages, **kwargs):
        raise RuntimeError("model boom")


class _RecordingEmitter:
    """Recording Emitter fake: captures every (room_id, event_type, payload)."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str, object]] = []

    def __call__(self, room_id: str, event_type: str, payload: object) -> None:
        self.events.append((room_id, event_type, payload))


def _llm_state() -> dict:
    """Minimal state for a direct llm_node call (no graph/checkpointer needed)."""
    return {
        "room_id": "room-1",
        "phase": "ACTIVE",
        "objective": "Obj",
        "context": {},
        "narration": [],
        "response_tools": [],
    }


def _deps(adapter: LLMAdapter, emitter: _RecordingEmitter) -> dict[str, object]:
    return {"adapter": adapter, "tools": [], "emitter": emitter}


# --- DEF-1/DEF-2: llm_node drives the real async surface -------------------


def test_llm_node_produces_narration_on_real_runnable_surface() -> None:
    """llm_node through a REAL LLMAdapter + real Runnable surface produces
    narration and stays OFF the error path.

    Red on revert: ``await bound.invoke(...)`` on this real-Runnable double
    awaits a bare AIMessage -> TypeError -> error path -> the "error" key /
    empty last_response assertions below fail. ``adapter._extract_content(...)``
    reverts likewise AttributeError onto the error path.
    """
    adapter = LLMAdapter(chat_model=_BindableFakeChatModel(responses=["The tavern falls silent."]))
    emitter = _RecordingEmitter()
    tg.set_dependencies(_deps(adapter, emitter))

    result = asyncio.run(tg.llm_node(_llm_state()))

    assert "error" not in result, f"llm_node fell into the error path: {result.get('error')}"
    assert result["last_response"] == {"narration": "The tavern falls silent.", "tools": []}
    assert result["response_tools"] == []
    assert result["narration"] == ["The tavern falls silent."]
    narrations = [ev for ev in emitter.events if ev[1] == "narration"]
    assert narrations == [("room-1", "narration", {"text": "The tavern falls silent."})]


# --- DEF-2b: LLMAdapter.complete drives the real async surface -------------


def test_complete_returns_text_through_real_ainvoke() -> None:
    """complete() through the REAL Runnable surface returns the assistant text.

    Red on revert: ``await self._model.invoke(...)`` awaits the fake's sync
    AIMessage -> TypeError raised out of complete().
    """
    adapter = LLMAdapter(chat_model=FakeListChatModel(responses=["Hello, GM."]))
    text = asyncio.run(adapter.complete([{"role": "user", "content": "hi"}]))
    assert text == "Hello, GM."


# --- NOTE: empty narration emits NO frame -----------------------------------


def test_empty_narration_emits_no_frame() -> None:
    """A model response with empty text emits NO narration frame (an empty
    frame would persist {"text": ""} store entries).

    Red on revert of the ``if narration:`` emitter guard: the recording emitter
    would capture a ("room-1", "narration", {"text": ""}) event.
    """
    adapter = LLMAdapter(chat_model=_BindableFakeChatModel(responses=[""]))
    emitter = _RecordingEmitter()
    tg.set_dependencies(_deps(adapter, emitter))

    result = asyncio.run(tg.llm_node(_llm_state()))

    assert "error" not in result, f"llm_node fell into the error path: {result.get('error')}"
    assert result["narration"] == []
    assert emitter.events == [], f"expected no emitted frames, got {emitter.events}"


# --- DEF-3: a failed turn is observable through the COMPILED graph ---------


def _graph_state() -> dict:
    """Minimal full-graph input (no engine needed: session_id None skips roster refresh)."""
    return {
        "room_id": "room-1",
        "phase": "ACTIVE",
        "session_id": None,
        "objective": "Obj",
        "context": {},
        "narration": [],
        "response_tools": [],
        "pending_approvals": [],
        "done": False,
    }


def test_failed_turn_observable_through_compiled_graph() -> None:
    """A REAL Runnable raising on ainvoke, through the REAL LLMAdapter into the
    COMPILED graph, yields an observable failed turn (E2E-U2, no fake contract).

    Goes through graph.ainvoke ONLY: direct node calls bypass langgraph's
    channel filtering, which is how DEF-3 (the undeclared ``error`` key
    silently dropped from State) shipped green. Red pre-fix on the very first
    assertion: the final state has no ``error`` key.
    """
    adapter = LLMAdapter(chat_model=_FailingFakeChatModel(responses=["unused"]))
    emitter = _RecordingEmitter()
    deps = {"adapter": adapter, "tools": [], "emitter": emitter, "checkpoint": None}
    graph = tg.build_graph(deps)
    result = asyncio.run(graph.ainvoke(_graph_state()))

    # 1. The error record SURVIVES the compiled run (the dropped channel, pre-fix).
    assert result.get("error") == {"stage": "llm_node", "message": "model boom"}

    # 2. Exactly ONE bridge narration frame through the emitter.
    bridges = [
        ev for ev in emitter.events if ev[1] == "narration" and ev[2] == {"text": tg.BRIDGE_TEXT}
    ]
    assert len(bridges) == 1
    assert bridges[0][0] == "room-1"
    assert len([ev for ev in emitter.events if ev[1] == "narration"]) == 1

    # 3. Fail-forward: the turn still publishes turn_complete.
    assert result["done"] is True
    turn_complete = [
        ev for ev in emitter.events if ev[1] == "event" and ev[2] == {"kind": "turn_complete"}
    ]
    assert len(turn_complete) == 1


# --- The trap itself: the sync invoke result cannot be awaited -------------


async def _await_sync_invoke(model: FakeListChatModel, messages: list[dict]) -> object:
    """The exact DEF-1/DEF-2b misuse: awaiting the sync invoke result."""
    return await model.invoke(messages)


def test_awaiting_sync_invoke_raises_type_error_the_regression_trap() -> None:
    """Pins WHY the old doubles masked the defect: on the real langchain
    surface ``invoke`` is sync and returns a bare message, so
    ``await model.invoke(...)`` raises TypeError. Any harness code that
    reverts to awaiting ``invoke`` therefore crashes into its error path --
    which the tests above assert against.
    """
    model = FakeListChatModel(responses=["x"])
    try:
        asyncio.run(_await_sync_invoke(model, [{"role": "user", "content": "hi"}]))
    except TypeError:
        pass
    else:
        raise AssertionError("expected TypeError when awaiting the sync invoke result")