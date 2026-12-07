"""LangGraph graph for the D&T harness turn loop (U4-4).

Shared State flows through nodes; LangGraph drives the loop; DM approval of gated tools is an Interrupt. Stdlib + langgraph only.
"""

from __future__ import annotations

import json
import operator
import uuid
from collections.abc import Callable, Mapping
from typing import Annotated, Any, TypedDict

from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.types import Interrupt

from backend.harness.tool_names import build_wire_map, resolve_name, sanitize_schemas


def replace(_prev, new):
    return new


def increment(prev: int, new: int) -> int:
    """Reducer that accumulates an integer delta (turn_count)."""
    return (prev or 0) + (new or 0)


def new_approval_id() -> str:
    """Generate a globally-unique approval_id (NEW-4 / A6).

    The id is an opaque string on the wire (the frontend only echoes it back), so
    its VALUE pattern carries no contract. Uniqueness is structural: an approval_id
    identifies ONE held approval, across every gate of every turn, for the lifetime
    of the process. A per-pending-set counter (the old f"approval-{len+1}")
    restarted at approval-1 for every gate once the pending list emptied, so a
    stale decision replayed while the next gate was parked could match the WRONG
    tool. uuid4 is used (not a process-local counter) because pending_approvals
    ARE persisted in the LangGraph SQLite checkpoint and the checkpoint DB
    survives process restarts (host_server.py: DNT_CHECKPOINT_DB): a counter
    seeded at import could re-issue an id that a resumed pre-restart checkpoint
    still holds pending. The thread_id counter (dispatcher _turn_seqs) also
    resets at startup, so stale per-turn checkpoints ARE reachable after restart.
    """
    return f"approval-{uuid.uuid4().hex}"


# Shared dependencies (engine, adapter, tiers, checkpoint) registered by set_dependencies() and read
# by nodes at call time. The engine is injected via this registry; nodes never import it.
_DEPS: dict[str, object] | None = None


def set_dependencies(deps: dict[str, object]) -> None:
    """Register shared dependencies (engine, adapter, tiers, checkpoint). Called by build_graph and tests."""
    global _DEPS
    _DEPS = deps


# Emitter (room_id, event_type, payload): a wire-free sink provided by the host bridge. Nodes call it to push
# graph-produced output to the transport. Injected via set_emitter() and read live from _DEPS at call time (never
# stored in state, so LangGraph never checkpoints it). Payloads are plain dicts/lists/strings -- harness code must
# never import backend.wire here.
Emitter = Callable[[str, str, Any], None]


def set_emitter(emitter: Emitter | None) -> None:
    """Register the output emitter used by nodes to push produced events to the transport."""
    global _DEPS
    if _DEPS is None:
        _DEPS = {}
    _DEPS["emitter"] = emitter


def should_continue(state: State) -> str:
    """Route the turn loop's next node from the shared turn state.

    Pure and idempotent: reads only state and returns a plain str for LangGraph edge selection.
    Precedence, exactly in order:
    0. __canceled__ truthy -> "publish" (rule 0, highest precedence: once the abandoned turn's
       checkpoint carries __canceled__ (set by handle_cancel), every later resume routes to
       publish so the dead turn cannot be resurrected by a later reaper resume). This wins over
       every other rule - phase, done, pending_approvals, response_tools.
    1. phase != "ACTIVE" -> "publish" (kickoff gate: while the room is not ACTIVE, no game-state
       tools run; every pass routes straight to publish).
    2. done truthy -> "publish" (turn complete).
    3. pending_approvals is a non-empty list -> "await_dm_decision" (a gated call is waiting for the DM).
    4. response_tools is a non-empty list -> "execute_tools" (the LLM produced tool calls to run).
    5. otherwise -> "publish" (no pending work -> finish).
    """
    if state.get("__canceled__"):
        return "publish"

    phase = state.get("phase")
    if phase != "ACTIVE":
        return "publish"
    if state.get("done"):
        return "publish"
    pending_approvals = state.get("pending_approvals")
    if pending_approvals and len(pending_approvals) > 0:
        return "await_dm_decision"
    response_tools = state.get("response_tools")
    if response_tools and len(response_tools) > 0:
        return "execute_tools"
    return "publish"


def assemble_context(state: State) -> State:
    """Assemble the LLM context payload and refresh the roster from the engine.

    Idempotent; safe to run before every LLM call. If session_id is set, the roster is
    refreshed from the engine. Encounter is NOT in context in V1: the graph has no encounter
    seam (the engine's encounter.get requires an encounter_id the graph does not have), so
    context["encounter"] stays at its seeded value -- documented V1 limitation. If the engine
    call raises, the error is recorded in the result's "error" key and the seeded roster is
    kept (never crash).

    Tool-results feedback (E2E-U4): context carries the per-turn tool_results TAIL (last 10)
    so the next LLM pass sees the structured consequences of its own tool calls (the loop's
    feedback leg). The tail is bounded ON PURPOSE -- the recursion cap makes >10 results per
    turn pathological; do not "fix" it by removing the slice without a token-cost analysis.
    """
    seeded_roster = state.get("roster") or []
    seeded_encounter = state.get("encounter")

    context = {
        "objective": state.get("objective") or "",
        "dm_instruction": state.get("dm_instruction") or "",
        "recent_chat": list(state.get("recent_chat") or [])[-10:],
        "recent_events": list(state.get("recent_events") or [])[-20:],
        "roster": seeded_roster,
        "encounter": seeded_encounter,
        "tool_results": list(state.get("tool_results") or [])[-10:],
    }

    session_id = state.get("session_id")
    if session_id is not None:
        try:
            engine = _DEPS["engine"]
            context["roster"] = engine.character_list(session_id)
        except Exception as exc:  # never crash; record stage/message, keep seeded roster  # noqa: BLE001
            context["error"] = {"stage": "assemble_context", "message": str(exc)}

    result = {
        "context": context,
        "roster": context.get("roster") or seeded_roster,
        "encounter": context.get("encounter") if context.get("encounter") is not None else seeded_encounter,
        "incremental_summary": state.get("incremental_summary"),
    }
    return result


# Fixed system bridge narration for a failed turn (request-lifecycle.md section 12: "record the error,
# narrate a short bridge, and continue"). ASCII-only; wording is a stakeholder sign-off item -- change here.
BRIDGE_TEXT = "The thread slips -- say on, and we roll right back into it."


# System prompt for the llm_node: the DM role (narrator, pace-keeper, referee) with one mechanical
# driver enforced. ASCII-only.
SYSTEM_PROMPT = (
    "You are the Dungeon Master: the NARRATOR, PACE-KEEPER, and REFEREE of a D&D session. "
    "Enforce ONE mechanical driver: narrate the scene and keep the pace, and only call tools for consequential changes."
    "Narrate the outcome of game actions; do not narrate the scene. Use the provided tools whenever a game action "
    "or durable state change is consequential; leave pure mechanical outcomes to the tools."
)


def _build_context_messages(context: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Build concise user messages from the assembled context payload (never the raw full history).

    Three user messages: objective/roster/encounter, then chat/events/summary, then the
    per-turn tool results (E2E-U4: this is the loop-closing feedback -- without it the
    second pass saw the identical context and could not narrate consequences). Tool results
    are the bounded tail assembled by assemble_context (last 10 per turn, ASCII-safe json);
    empty renders as "none" so the no-tools path stays close to the original shape.
    """
    recent_chat = list((context.get("recent_chat") or [])[-10:])
    recent_events = list((context.get("recent_events") or [])[-20:])

    messages: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": (
                f"Objective: {context.get('objective') or ''}\n"
                f"DM instruction: {context.get('dm_instruction') or 'none'}\n"
                f"Roster: {json.dumps(context.get('roster') or [], ensure_ascii=True)}\n"
                f"Encounter: {json.dumps(context.get('encounter'), ensure_ascii=True)}"
            ),
        }
    ]
    messages.append(
        {
            "role": "user",
            "content": (
                f"Recent chat ({len(recent_chat)} entries): {json.dumps(recent_chat, ensure_ascii=True)}\n"
                f"Recent events ({len(recent_events)} entries): {json.dumps(recent_events, ensure_ascii=True)}\n"
                f"Incremental summary: {context.get('incremental_summary') or 'none'}"
            ),
        }
    )
    tool_results = list(context.get("tool_results") or [])
    messages.append(
        {
            "role": "user",
            "content": (
                f"Tool results this turn ({len(tool_results)} entries): "
                f"{json.dumps(tool_results, ensure_ascii=True) if tool_results else 'none'}"
            ),
        }
    )
    return messages


async def llm_node(state: State) -> State:
    """Call the LLM adapter with system prompt + assembled context + bound tool schemas, then normalize the response.

    Idempotent; safe to run before every pass. Any exception while building/binding/invoking the model is
    recorded in state["error"] ({"stage": "llm_node", "message": ...}) with an empty response and empty
    response_tools; the node never crashes the graph. On failure the node also narrates ONE fixed system
    bridge (BRIDGE_TEXT) through the emitter (request-lifecycle.md section 12), GUARDED so a closed/unknown
    room cannot crash the turn. One-bridge-per-turn invariant: the error path empties response_tools, so
    should_continue rule 5 routes straight to publish -- the error path can never loop back through
    llm_node within a turn. If a future change lets it loop, bridges would repeat.
    """
    adapter = _DEPS["adapter"]
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, *_build_context_messages(state.get("context") or {})]

    try:
        # E2E-U5 (DEF-5): bind SANITIZED COPIES of the engine schemas -- the model sees
        # wire-safe names (dice_roll), because OpenAI-compatible APIs reject dotted
        # function names with a 400. deps["tools"] itself stays the verbatim engine list
        # (single source of truth for both bind-sanitize and execute-resolve).
        bound = adapter.bind_tools(sanitize_schemas(_DEPS["tools"] or []))
        # Real langchain Runnable contract: .invoke() is SYNC (returns an AIMessage that
        # cannot be awaited) and .ainvoke() is the async surface. Awaiting .invoke() would
        # block the event loop AND raise TypeError, swallowed by the error path below.
        response = await bound.ainvoke(messages)
        narration = adapter.extract_content(response) or ""
        response_tools = list(getattr(response, "tool_calls", []) or [])
    except Exception as exc:  # never crash; record stage/message and return an empty response  # noqa: BLE001
        # Narrate the ONE system bridge (request-lifecycle.md:487-488). The emit is GUARDED: the bridge's
        # narration branch is fail-loud (RoomNotFoundError/RoomClosedError propagate), and an unguarded emit
        # here would crash the very turn this path reports. Fail-forward: the State error record (the primary
        # observability) is returned regardless of whether the emit succeeds.
        try:
            if _DEPS is not None and _DEPS.get("emitter"):
                _DEPS["emitter"](state["room_id"], "narration", {"text": BRIDGE_TEXT})
        except Exception:  # noqa: BLE001, S110  # a closed/unknown room must NOT crash the turn
            pass
        # E2E-U5 (DEF-6): capture the provider body when the adapter knows how to extract
        # it (openai APIStatusError carries the actionable body in exc.response.text,
        # which str(exc) drops). getattr probe: injected test adapters without the method
        # fall back to str(exc); any failure of the describer itself also falls back.
        describe = getattr(_DEPS.get("adapter"), "describe_error", None) if _DEPS is not None else None
        try:
            message = describe(exc) if callable(describe) else str(exc)
        except Exception:  # noqa: BLE001  # describe_error must never raise; belt-and-braces
            message = str(exc)
        return {
            "error": {"stage": "llm_node", "message": message},
            "last_response": {"narration": "", "tools": []},
            "response_tools": [],
            "narration": list(state.get("narration") or []),
            "objective": state.get("objective"),
        }

    last_response = {"narration": narration, "tools": response_tools}

    if narration:
        narration_list = list(state.get("narration") or [])
        narration_list.append(narration)
    else:
        narration_list = list(state.get("narration") or [])

    # Push the produced narration line to the transport (wire-free emitter via _DEPS). This is the live, per-line
    # emission publish() promised: narration reaches the wire incrementally here, not batched at the terminal
    # node. Emit only when there IS text: an empty narration frame would persist {"text": ""} store entries.
    if narration and _DEPS is not None and _DEPS.get("emitter"):
        _DEPS["emitter"](state["room_id"], "narration", {"text": narration})

    return {
        "last_response": last_response,
        "response_tools": response_tools,
        "narration": narration_list,
        "objective": state.get("objective"),
    }


async def execute_tools(state: State) -> State:
    """Execute AUTO/NOTIFY tool calls via the engine; HOLD GATED calls for DM approval.

    Idempotent; safe to run once per pass. The tool_results and pending_approvals use replace reducers,
    so only newly added items are returned. GATED calls are held in pending_approvals (NOT executed);
    this node does NOT raise the interrupt - the graph routes to await_dm_decision via should_continue,
    which raises GraphInterrupt to pause for the DM decision. Otherwise the accumulated state deltas are
    returned.
    """
    response_tools = state.get("response_tools") or []
    if not response_tools:
        return {"tool_results": [], "pending_approvals": state.get("pending_approvals") or []}

    pending_approvals = list(state.get("pending_approvals") or [])
    tool_results: list[dict[str, Any]] = []

    # E2E-U5 (DEF-5): map model-emitted WIRE names back to REAL engine names BEFORE the
    # tier lookup. The tier registry is keyed by dotted names and defaults UNKNOWN tools
    # to AUTO, so a sanitized name reaching get_tier would silently disable the DM
    # approval gate. Built once per invocation from the SAME _DEPS["tools"] the bind
    # step sanitized (no cross-call cache: register_tools may late-populate deps).
    wire_map = build_wire_map(_DEPS.get("tools") or [])

    for call in response_tools:
        # Identity pass-through: real (dotted) names and unknown names are unchanged,
        # so pre-sanitization fakes and hallucinated names behave as before.
        name = resolve_name(call.get("name"), wire_map)
        args = call.get("args")
        try:
            tier = _DEPS["tiers"].get_tier(name, args)
        except Exception as exc:  # never crash; record a structured error result  # noqa: BLE001
            tool_results.append(
                {
                    "tool": name,
                    "args": args,
                    "result": None,
                    "tier": "unknown",
                    "gated": False,
                    "error": {"stage": "execute_tools", "message": str(exc)},
                }
            )
            continue

        if tier.value >= 2:  # GATED: HOLD for DM approval, do not execute
            pending_approvals.append(
                {
                    "approval_id": new_approval_id(),
                    "tool": name,
                    "args": args,
                    "summary": f"{name}: {json.dumps(args, ensure_ascii=True)}",
                    "tier": "gated",
                }
            )
            continue

        try:
            result = await _DEPS["engine"].call_tool(name, args)
        except Exception as exc:  # never crash; record a structured error result  # noqa: BLE001
            tool_results.append(
                {
                    "tool": name,
                    "args": args,
                    "result": None,
                    "tier": str(tier.value),
                    "gated": False,
                    "error": {"stage": "execute_tools", "message": str(exc)},
                }
            )
            continue

        tool_results.append(
            {
                "tool": name,
                "args": args,
                "result": result,
                "tier": str(tier.value),
                "gated": False,
            }
        )

    return {"tool_results": tool_results, "pending_approvals": pending_approvals}


async def await_dm_decision(state: State) -> State:
    """Pause the graph for the DM decision on gated tool calls.

    should_continue routes to this node when pending_approvals is non-empty (execute_tools holds GATED
    calls, does NOT execute and does NOT raise the interrupt). This node RAISES GraphInterrupt to pause
    the graph so the host can request the DM's decision. The Interrupt value carries the pending
    approvals so the host can emit a pending_approval wire event (approval_id + tool summary) and block
    until the DM decides. On resume (the host does update_state(config, {"__interrupt__": True}, as_node=
    "await_dm_decision") then ainvoke(None, config)), the graph continues into apply_dm_decision (node 6,
    built separately).

    Idempotent; safe to run once per pass. This node does NOT execute tools, does NOT read the engine,
    and does NOT compute tiers - it only surfaces the pending approvals and pauses.
    """
    pending_approvals = state.get("pending_approvals") or []
    if not pending_approvals:
        return {}

    raise GraphInterrupt([Interrupt({"stage": "await_dm_decision", "approvals": pending_approvals})])


async def apply_dm_decision(state: State) -> State:
    """Apply the DM decision (approve/decline/edit) captured in the channel before resume to the pending approvals.

    Post-resume node (node 6). The DM decision lives in a channel BEFORE the resume (the host clears the
    pause with update_state({"__interrupt__": True}, as_node="await_dm_decision") then ainvoke(None, config));
    this node reads it from state and processes it against the pending approvals. For each approval the
    decision matches (by approval_id, or when approval_id is absent meaning ALL pending approvals), the
    matched approval is acted on: approved gated tools are executed via the engine (structured tool_result),
    declined approvals are discarded (the gated tool never commits - nothing appended), and an edit decision
    re-runs the tool with the edited args merged into the tool args (structured tool_result with "edited":
    True). Matched approvals are cleared; unmatched approvals remain pending for a later decision.

    Structured tool_results and pending_approvals deltas are returned (the tool_results reducer is replace, so
    only newly added items are returned). call_tool errors are recorded as structured error tool_results (never
    crash). Safe to run once per resume; reads only state and the engine (via _DEPS). ASCII-only; no engine import.
    """
    dm_decision = state.get("dm_decision") or {}
    action = dm_decision.get("action")
    if action is None:  # missing/unknown action -> safe failure mode: discard everything
        action = "decline"

    pending_approvals = list(state.get("pending_approvals") or [])
    approval_id = dm_decision.get("approval_id")
    edits = dm_decision.get("edits") or {}

    tool_results: list[dict[str, Any]] = []

    for approval in pending_approvals:
        matched = (approval_id is None) or (approval.get("approval_id") == approval_id)
        if not matched:
            continue  # unmatched -> leave pending; a later decision handles it

        name = approval.get("tool")
        args = approval.get("args") or {}
        tier = approval.get("tier")

        if action == "approve":
            try:
                result = await _DEPS["engine"].call_tool(name, args)
            except Exception as exc:  # never crash; record a structured error result  # noqa: BLE001
                tool_results.append(
                    {
                        "tool": name,
                        "args": args,
                        "result": None,
                        "tier": tier,
                        "gated": True,
                        "error": {"stage": "apply_dm_decision", "message": str(exc)},
                    }
                )
                continue
            tool_results.append(
                {
                    "tool": name,
                    "args": args,
                    "result": result,
                    "tier": tier,
                    "gated": True,
                }
            )

        elif action == "decline" or action == "reject":
            # Discard: the gated tool never commits; nothing is appended. Both the graph's
            # native "decline" and the wire's "reject" (approval round-trip) map here.
            continue

        elif action == "edit":
            new_args = {**(args or {}), **edits}
            try:
                result = await _DEPS["engine"].call_tool(name, new_args)
            except Exception as exc:  # never crash; record a structured error result  # noqa: BLE001
                tool_results.append(
                    {
                        "tool": name,
                        "args": new_args,
                        "result": None,
                        "tier": tier,
                        "gated": True,
                        "error": {"stage": "apply_dm_decision", "message": str(exc)},
                    }
                )
                continue
            tool_results.append(
                {
                    "tool": name,
                    "args": new_args,
                    "result": result,
                    "tier": tier,
                    "gated": True,
                    "edited": True,
                }
            )
            continue

    # Clear the approvals acted upon (same match rule); keep the remaining approvals pending.
    remaining = [
        approval
        for approval in pending_approvals
        if not ((approval_id is None) or (approval.get("approval_id") == approval_id))
    ]

    return {
        "tool_results": tool_results,
        "pending_approvals": remaining,
    }


def publish(state: State) -> State:
    """Finish node: the terminal node of the turn graph (langgraph-design.md section 4.7).

    Mark the turn complete (done -> True). Per request-lifecycle.md section 11 / langgraph-design.md
    section 4.7, publish does NOT accumulate or batch narration: narration and per-tool-result
    state changes were already emitted incrementally during the loop. publish does not read the
    engine/adapter, does not execute tools, and emits to no wire - it only finalizes the turn.
    The done field uses the module-level replace reducer, so only the new value is returned.
    """
    done = True
    # Emit turn_count once so the increment reducer advances it (one per turn).
    # Signal turn completion on the wire so the frontend can advance its UI.
    if _DEPS is not None and _DEPS.get("emitter"):
        _DEPS["emitter"](state["room_id"], "event", {"kind": "turn_complete"})
    return {"done": done, "turn_count": 1}


class State(TypedDict):
    room_id: str
    phase: str
    session_id: str | None
    world_id: str | None
    turn_actor: dict[str, Any] | None
    objective: str
    context: dict[str, Any]
    last_response: dict[str, Any]
    response_tools: Annotated[list[dict[str, Any]], replace]
    tool_results: Annotated[list[dict[str, Any]], operator.add]
    pending_approvals: Annotated[list[dict[str, Any]], replace]
    narration: Annotated[list[str], replace]
    roster: Annotated[list[dict[str, Any]], replace]
    encounter: dict[str, Any] | None
    recent_chat: Annotated[list[dict[str, Any]], replace]
    recent_events: Annotated[list[dict[str, Any]], replace]
    dm_instruction: str
    dm_decision: dict[str, Any] | None
    done: bool
    __canceled__: bool
    # Run-level lifecycle error record {stage, message} (request-lifecycle.md:293,484). Plain overwrite
    # channel (NO Annotated reducer): last writer wins; cleared at run start (_fresh_state seeds {}).
    error: dict[str, Any]
    turn_count: Annotated[int, increment]
    incremental_summary: str


def build_graph(deps: dict[str, object]):
    """Build and compile the turn graph (node 7, langgraph-design.md section 4.3).

    Registers the dependencies (set_dependencies) and wires the nodes/edges of the turn loop. One
    graph is compiled once and reused; the DM drives multiple turns against it. The approval gate is
    a manual edge: execute_tools / await_dm_decision loop back through assemble_context -> llm_node ->
    should_continue; publish is the terminal (END) node. The reducer semantics of the State fields are
    defined by the Annotated types above (operator.add for tool_results; replace for the rest).
    """
    set_dependencies(deps)

    graph = StateGraph(State)
    graph.add_node("assemble_context", assemble_context)
    graph.add_node("llm_node", llm_node)
    graph.add_node("execute_tools", execute_tools)
    graph.add_node("await_dm_decision", await_dm_decision)
    graph.add_node("apply_dm_decision", apply_dm_decision)
    graph.add_node("publish", publish)

    graph.add_edge(START, "assemble_context")
    graph.add_edge("assemble_context", "llm_node")

    graph.add_conditional_edges(
        "llm_node",
        should_continue,
        {
            "execute_tools": "execute_tools",
            "await_dm_decision": "await_dm_decision",
            "publish": "publish",
        },
    )

    graph.add_edge("execute_tools", "assemble_context")
    graph.add_edge("await_dm_decision", "apply_dm_decision")
    graph.add_edge("apply_dm_decision", "assemble_context")
    graph.add_edge("publish", END)

    return graph.compile(checkpointer=deps.get("checkpoint"))

