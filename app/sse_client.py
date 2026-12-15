"""Reusable SSE line parser and streaming chat client for Atlas."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Callable, Iterable, Iterator
from typing import Any

import httpx


def parse_sse_lines(lines: Iterable[str]) -> Iterator[tuple[str, dict[str, Any] | str]]:
    """Parse raw SSE text lines into `(event_name, parsed_data)` tuples."""
    event_name = "message"
    data_lines: list[str] = []

    for raw_line in lines:
        line = raw_line.rstrip("\r\n")
        if line == "":
            if data_lines:
                raw_data = "\n".join(data_lines)
                try:
                    parsed: dict[str, Any] | str = json.loads(raw_data)
                except json.JSONDecodeError:
                    parsed = raw_data
                yield event_name, parsed
            event_name = "message"
            data_lines = []
            continue

        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[len("event:") :].strip() or "message"
        elif line.startswith("data:"):
            data_lines.append(line[len("data:") :].lstrip())

    if data_lines:
        raw_data = "\n".join(data_lines)
        try:
            parsed_tail: dict[str, Any] | str = json.loads(raw_data)
        except json.JSONDecodeError:
            parsed_tail = raw_data
        yield event_name, parsed_tail


async def stream_chat_sse(
    url: str,
    *,
    tenant_id: str,
    session_id: str,
    query: str,
    api_key: str | None = None,
    on_token: Callable[[str], None] | None = None,
    timeout_seconds: float = 60.0,
) -> dict[str, Any]:
    """Stream `POST /chat` SSE tokens and return final collected result."""
    endpoint = url.rstrip("/") + "/chat"
    headers = {"X-Tenant-ID": tenant_id}
    if api_key:
        headers["X-API-Key"] = api_key
    payload = {
        "tenant_id": tenant_id,
        "session_id": session_id,
        "query": query,
        "stream": True,
    }

    tokens: list[str] = []
    citations: list[dict[str, Any]] = []
    done_data: dict[str, Any] = {}
    error_data: dict[str, Any] | None = None

    event_name = "message"
    data_lines: list[str] = []

    async with (
        httpx.AsyncClient(timeout=timeout_seconds) as client,
        client.stream(
            "POST",
            endpoint,
            headers=headers,
            json=payload,
        ) as resp,
    ):
        resp.raise_for_status()
        async for raw_line in resp.aiter_lines():
            line = raw_line.rstrip("\r\n")
            if line == "":
                if data_lines:
                    raw_data = "\n".join(data_lines)
                    try:
                        parsed: Any = json.loads(raw_data)
                    except json.JSONDecodeError:
                        parsed = raw_data

                    if event_name == "token" and isinstance(parsed, dict):
                        delta = str(parsed.get("delta") or "")
                        if delta:
                            tokens.append(delta)
                            if on_token is not None:
                                on_token(delta)
                    elif event_name == "citation" and isinstance(parsed, dict):
                        citations.append(parsed)
                    elif event_name == "done" and isinstance(parsed, dict):
                        done_data = parsed
                    elif event_name == "error" and isinstance(parsed, dict):
                        error_data = parsed
                event_name = "message"
                data_lines = []
                continue

            if line.startswith("event:"):
                event_name = line[len("event:") :].strip() or "message"
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].lstrip())

    if error_data is not None:
        raise RuntimeError(f"SSE error event received: {error_data}")

    return {
        "answer": done_data.get("answer") or "".join(tokens),
        "citations": done_data.get("citations") or citations,
        "done": done_data,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `python -m app.sse_client`."""
    parser = argparse.ArgumentParser(description="Atlas SSE streaming chat client.")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="Base URL of Atlas API.")
    parser.add_argument("--tenant", required=True, help="Tenant slug (e.g. acme).")
    parser.add_argument("--session", default="cli-session", help="Session ID.")
    parser.add_argument("--query", required=True, help="Support question to ask.")
    parser.add_argument("--api-key", default=None, help="Optional X-API-Key value.")
    args = parser.parse_args(argv)

    result = asyncio.run(
        stream_chat_sse(
            args.url,
            tenant_id=args.tenant,
            session_id=args.session,
            query=args.query,
            api_key=args.api_key,
            on_token=lambda delta: print(delta, end="", flush=True),
        )
    )
    print("\n\n--- Citations ---")
    print(json.dumps(result["citations"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "main",
    "parse_sse_lines",
    "stream_chat_sse",
]
