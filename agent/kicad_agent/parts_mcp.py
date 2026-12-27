"""Client for the KiCad parts MCP server (streamable HTTP).

Settings come from ~/.config/kicad-agent/parts.env:
    PARTS_URL=http://cnat.local:8765
    PARTS_TOKEN=<bearer token>

Requires the official client: pip install mcp   (inside ~/kicad-agent/.venv)
"""
import asyncio
import json
from pathlib import Path

from mcp import ClientSession
import httpx

try:  # newer mcp releases
    from mcp.client.streamable_http import streamable_http_client as _transport
    NEW_API = True
except ImportError:  # older mcp releases
    from mcp.client.streamable_http import streamablehttp_client as _transport
    NEW_API = False

PARTS_ENV = Path.home() / ".config/kicad-agent/parts.env"


def load_parts_env() -> dict:
    cfg = {}
    for line in PARTS_ENV.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            cfg[key.strip()] = value.strip()
    for key in ("PARTS_URL", "PARTS_TOKEN"):
        if not cfg.get(key):
            raise RuntimeError(f"missing {key} in {PARTS_ENV}")
    return cfg


async def _run(streams, fn):
    async with ClientSession(streams[0], streams[1]) as session:
        await session.initialize()
        return await fn(session)


async def _open_and_run(url, headers, fn):
    if NEW_API:
        async with httpx.AsyncClient(headers=headers, timeout=60) as http:
            async with _transport(url, http_client=http) as streams:
                return await _run(streams, fn)
    async with _transport(url, headers=headers) as streams:
        return await _run(streams, fn)


async def _with_session(fn):
    """Open one MCP session, run fn(session), and close it.

    anyio wraps failures in an ExceptionGroup whose message hides the cause,
    so the underlying errors are re-raised with their own text.
    """
    cfg = load_parts_env()
    url = cfg["PARTS_URL"].rstrip("/") + "/mcp"
    headers = {"Authorization": f"Bearer {cfg['PARTS_TOKEN']}"}
    try:
        return await _open_and_run(url, headers, fn)
    except Exception as e:
        leaves = list(_leaf_errors(e))
        if leaves and leaves != [e]:
            detail = "; ".join(f"{type(x).__name__}: {x}" for x in leaves)
            raise RuntimeError(f"parts server error: {detail}") from e
        raise


def _leaf_errors(e):
    """Yield the innermost exceptions, unwrapping any nested exception groups."""
    subs = getattr(e, "exceptions", None)
    if subs:
        for sub in subs:
            yield from _leaf_errors(sub)
    else:
        yield e


def list_parts_tools() -> list[dict]:
    """Tools from the server, in the OpenAI function-calling format the local model expects."""
    async def fetch(session):
        return (await session.list_tools()).tools

    tools = asyncio.run(_with_session(fetch))
    return [
        {"type": "function", "function": {
            "name": t.name,
            "description": t.description or "",
            "parameters": (getattr(t, "inputSchema", None) or getattr(t, "input_schema", None)
                           or {"type": "object", "properties": {}}),
        }}
        for t in tools
    ]


_SOURCES = {}   # plan-fix v1.2: library sources already fetched in this run
_READ_ONLY = {"search_parts", "browse_library", "list_libraries", "find_in_datasheet", "read_datasheet",
              "bom_parts", "names_in_datasheet", "numbers_in_datasheet", "fetch_datasheet"}


def call_parts_tool(name: str, args: dict) -> str:
    """Call one tool on the server. Library sources are remembered until a tool that may change a library is called."""
    if name != "get_part_source":
        if name not in _READ_ONLY:
            _SOURCES.clear()
        return _call_parts_tool(name, args)
    key = json.dumps(args, sort_keys=True)
    if key not in _SOURCES:
        out = _call_parts_tool(name, args)
        try:
            ok = bool(json.loads(out).get("source"))
        except (ValueError, AttributeError):
            ok = False
        if not ok:
            return out
        _SOURCES[key] = out
    return _SOURCES[key]


def _call_parts_tool(name: str, args: dict) -> str:
    """Call one tool on the server and return its text output."""
    async def call(session):
        result = await session.call_tool(name, args)
        texts = [c.text for c in result.content if getattr(c, "type", "") == "text"]
        if getattr(result, "is_error", None) or getattr(result, "isError", False):
            return json.dumps({"error": "\n".join(texts) or "tool reported an error"})
        return "\n".join(texts) or json.dumps({"ok": True})

    return asyncio.run(_with_session(call))
