from __future__ import annotations

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver


class CheckpointStore:
    """Thin async facade over AsyncSqliteSaver.

    Manages the SQLite checkpoint store lifecycle (create -> setup -> close)
    and exposes the underlying saver for ``graph.compile(checkpointer=...)``.

    The store is owned by the harness for the lifetime of a room run. The
    compiled LangGraph graph holds the saver via ``checkpointer``; this class
    only creates, sets up, and closes the underlying connection.
    """

    def __init__(self, context_manager, saver):
        self._cm = context_manager
        self._saver = saver

    @classmethod
    async def connect(cls, path: str) -> CheckpointStore:
        cm = AsyncSqliteSaver.from_conn_string(path)
        saver = await cm.__aenter__()
        await saver.setup()
        return cls(cm, saver)

    @property
    def saver(self) -> AsyncSqliteSaver:
        return self._saver

    async def close(self) -> None:
        if self._cm is not None:
            await self._cm.__aexit__(None, None, None)
            self._cm = None
            self._saver = None
