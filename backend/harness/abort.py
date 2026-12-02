from __future__ import annotations

# Cooperative + gate-pause abort seams for the DNT turn run-loop.
#
# Both functions are thin wrappers around verified langgraph primitives. The real
# checkpoint-safety and cancellation logic lives in langgraph; these are the
# documented seam that Unit 5-2 exposes to the rest of the backend so the run-loop
# does not reach into langgraph internals directly.
#
# stdlib + langgraph only. ASCII only. Modern type syntax (str | None).
from langgraph.runtime import RunControl


def request_drain(control: RunControl) -> None:
    """Request a cooperative drain of the in-flight run (case (b) RUNNING cancel).

    Calls control.request_drain("cancel"). The current node runs to completion; the
    run stops cleanly at the NEXT super-step boundary; langgraph.errors.GraphDrained
    is raised. Checkpoint stays intact and resumable via graph.ainvoke(None, config).
    No mid-node work lost. This is the native clean-stop mechanism (PATH B); primary
    path for case (b).
    """
    control.request_drain("cancel")


async def mark_canceled(graph, config) -> None:
    """Case (a) gate-pause cancel: set a terminal marker in the abandoned checkpoint.

    await graph.aupdate_state(config, {"__canceled__": True}). The checkpoint is NOT
    resumed (no apply_dm_decision). The marker stops any future resume cleanly ONLY because
    Unit 5-4 routes turn_graph.should_continue to treat __canceled__ as "publish" (-> END);
    without that routing the marker is inert. Defense-in-depth so a stray resume of the
    abandoned checkpoint stops at END instead of re-entering the gate nondeterministically.

    NOTE: this is ``async def`` (not a plain ``def``) because langgraph 1.2.24's
    ``aupdate_state`` is an async coroutine and must be awaited -- a sync wrapper would
    emit 'coroutine never awaited' and leave the marker unset.
    """
    await graph.aupdate_state(config, {"__canceled__": True})
