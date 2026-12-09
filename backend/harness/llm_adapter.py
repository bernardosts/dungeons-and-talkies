# Dungeons & Talkies - harness LLM adapter.
# Thin wrapper around a langchain ChatOpenAI-compatible chat model (langchain owns the HTTP client). Stdlib only.
from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from typing import Any

from langchain_openai import ChatOpenAI


class LLMError(Exception):
    """Raised when the endpoint errors (non-2xx) or returns an unparseable response."""


def _extract_content(response: Any) -> str | None:
    """Extract assistant text from a langchain AIMessage.

    Read ``response.content`` first: a ``str`` is returned as-is; a list of
    content blocks is flattened to text (str items and ``text`` blocks), and
    the concatenation is returned when non-empty. If nothing textual is
    present in ``content``, fall back to a ``reasoning_content`` string.
    Returns ``None`` when no textual content is available.
    """
    content = getattr(response, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                piece = item.get("text")
                if isinstance(piece, str):
                    parts.append(piece)
        if parts:
            return "".join(parts)
    reasoning = getattr(response, "reasoning_content", None)
    if isinstance(reasoning, str) and reasoning:
        return reasoning
    return None


DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


class LLMAdapter:
    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        api_key: str | None = None,
        model: str | None = None,
        chat_model: ChatOpenAI | None = None,
    ):
        # WHY: langchain's ChatOpenAI appends "/chat/completions" to base_url
        # itself; a base_url that already carries the full endpoint URL causes
        # a doubled path and provider 404. Normalize suffix-carrying base URLs
        # back to the API root (this is the single choke point before the
        # ChatOpenAI construction below).
        base_url = (
            base_url.removesuffix("/chat/completions/")
            .removesuffix("/chat/completions")
            .removesuffix("/")
        )
        self._model = chat_model
        if self._model is None:
            self._model = ChatOpenAI(
                base_url=base_url, api_key=api_key, model=model
            )

    @property
    def chat_model(self) -> ChatOpenAI | None:
        return self._model

    def bind_tools(self, tools: Sequence[Any]) -> Any:
        """Attach the given tools to the chat model for native tool calling.

        U4-4's llm_node attaches engine tool schemas here before invoking the
        model so it can call them natively. Returns the bound model, which keeps
        the langchain Runnable contract: ``invoke()`` is SYNC, ``ainvoke()`` is
        the async surface (never await ``invoke()``).
        """
        return self._model.bind_tools(tools)

    def extract_content(self, response: Any) -> str | None:
        """Extract assistant text from a langchain message (public surface).

        Delegates to the module-level ``_extract_content`` so the extractor
        stays single-sourced; turn_graph calls this instead of reaching for a
        private attribute that does not exist on this class.
        """
        return _extract_content(response)

    def describe_error(self, exc: BaseException) -> str:
        """One-line error description for the State error record (E2E-U5 / DEF-6).

        For openai APIStatusError-shaped exceptions (any exception exposing a
        ``.response`` with ``.text``, else a parsed ``.body``), appends a
        truncated (<=500 char), ASCII-escaped provider body -- ``str(exc)``
        alone is just "Error code: 400 - Provider returned error" and drops
        the actionable body. For ANY other exception (or missing/unreadable
        body) returns ``str(exc)`` unchanged. All extraction is getattr-based
        and defensive: this method NEVER raises. Response bodies never carry
        the API key (it rides request headers); truncation bounds any echo of
        request content per the no-secret-logging convention.
        """
        base = str(exc)
        try:
            resp = getattr(exc, "response", None)
            text = ""
            try:
                raw = getattr(resp, "text", "")
                if isinstance(raw, str):
                    text = raw
            except Exception:  # noqa: BLE001  # unreadable body -> fall through
                text = ""
            if not text:
                body = getattr(exc, "body", None)
                if body is not None:
                    try:
                        text = json.dumps(body, ensure_ascii=True)
                    except Exception:  # noqa: BLE001  # unserializable body -> no snippet
                        text = ""
            if not text:
                return base
            snippet = text[:500]  # hard cap BEFORE escaping (escaping only widens)
            snippet = snippet.encode("ascii", "backslashreplace").decode("ascii")
            snippet = "".join(ch for ch in snippet if ch.isprintable())  # strip control chars
            return f"{base} | provider body: {snippet}"
        except Exception:  # noqa: BLE001  # describe_error must never raise; degrade to str(exc)
            return base

    async def complete(
        self, messages: Sequence[Mapping[str, object]]
    ) -> str:
        """Run the chat model with the messages and return its text content.

        Per-call temperature/max_tokens are construction-time settings now;
        invoke the model through langchain's async surface (``ainvoke`` -- the
        sync ``invoke`` blocks the event loop and returns a bare message that
        cannot be awaited) and return the assistant text.
        """
        response = await self._model.ainvoke(list(messages))
        content = _extract_content(response)
        if not content:
            raise LLMError("no content extractable from response")
        return content


def default_adapter() -> LLMAdapter:
    """Build an LLMAdapter from os.environ (OPENROUTER_BASE_URL, OPENROUTER_API_KEY,
    LLM_MODEL). Raise LLMError if any of the three is missing/empty."""
    base_url = os.environ.get("OPENROUTER_BASE_URL")
    api_key = os.environ.get("OPENROUTER_API_KEY")
    model = os.environ.get("LLM_MODEL")
    for name, value in (
        ("OPENROUTER_BASE_URL", base_url),
        ("OPENROUTER_API_KEY", api_key),
        ("LLM_MODEL", model),
    ):
        if not value:
            raise LLMError(f"missing required environment variable: {name}")
    return LLMAdapter(base_url=base_url, api_key=api_key, model=model)
