"""ClusterHub parts-agent tool server - for a local LLM (Qwen via Open WebUI, LM Studio, Qwen-Agent, qwen-code, Cline...).

One process, two front doors with identical tools:
  MCP (streamable HTTP):   http://<pi5>:8765/mcp
  OpenAPI tool server:     http://<pi5>:8765/openapi.json   (Open WebUI "Tool server" / any function-calling client)
Auth: Authorization: Bearer $AGENT_TOOLS_TOKEN

uvicorn agent_server:app --host 0.0.0.0 --port 8765
"""
import contextlib
import inspect
import os
import secrets
from typing import List, Literal, Optional

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, create_model

import core
import partlib
import parts
import partsgen

TOKEN = os.environ.get("AGENT_TOOLS_TOKEN", "")
HUB_URL = os.environ.get("HUB_PUBLIC_URL", "http://localhost:8080").rstrip("/")

INSTRUCTIONS = """Tools for the KiCad parts library and datasheet collection (KiCad 9, mm units).

Workflow for a new part:
1. search_parts(query=<MPN or name>) - matches anywhere in names; reuse an existing symbol/footprint if one fits
   (KiCad's standard libraries are indexed too). list_libraries / browse_library to look through a whole library.
2. If no datasheet: fetch_datasheet(url=...).
3. find_in_datasheet(datasheet, "pin configuration") and (..., "package dimensions" or "land pattern") to get page numbers,
   then read_datasheet(datasheet, first_page, last_page) on just those pages.
4. create_symbol(...) with every pin: number, name exactly as the datasheet, electrical type
   (power_in for supplies/GND, input, output, bidirectional, passive, open_collector, no_connect).
   Put supplies/inputs on the left, outputs on the right, GND on the bottom when sensible.
5. create_footprint(...) from the datasheet's RECOMMENDED LAND PATTERN (not the package outline): pad centres in mm
   relative to the part centre, +x right, +y DOWN, pad 1 normally top-left. Give body_width_mm/body_height_mm.
   Prefer an existing standard footprint (e.g. Package_SO:SOIC-8_3.9x4.9mm_P1.27mm) when the package is standard.
6. Run once with save=false, read the summary/errors, fix, then call again with save=true.
Name libraries like Powell_<Category> (e.g. Powell_Drivers). Never invent pin data - read it from the datasheet."""

# ------------------------------------------------------------------ tool implementations
core.init_db()
with core.db() as _c:
    _c.executescript(parts.SCHEMA)
os.makedirs(os.path.join(parts.DATA, "tmp"), exist_ok=True)


def _preview(res):
    pid = res.pop("preview_id", None)
    if pid:
        res["preview_url"] = f"{HUB_URL}/parts/preview/{pid}.png"
    return res


def _clean(res, include_source):
    res = dict(res)
    if not include_source:
        res.pop("normalized", None)
    return _preview(res)


def search_parts(query: str, kind: Literal["all", "symbol", "footprint", "datasheet"] = "all", limit: int = 15,
                 offset: int = 0) -> dict:
    """Search symbols, footprints and datasheets. Matches anywhere in names (e.g. 'F407', '27301', 'P1.27mm') plus
    value, MPN, footprint, keywords and datasheet text. parts_total/datasheets_total give the full count; page with offset."""
    r = parts.search(core.db, query, kind, limit=max(1, min(limit, 50)), offset=offset)
    for p in r["parts"]:
        p.pop("score", None); p.pop("id", None)
    for d in r["datasheets"]:
        d.pop("score", None)
    return r


def list_libraries(kind: Literal["all", "symbol", "footprint"] = "all", filter: str = "") -> dict:
    """List every indexed library with its part count (optionally filter by name). New parts are saved to write_dir."""
    r = parts.libraries(core.db, kind, filter)
    r["write_dir"] = partlib.WRITE_DIR
    return r


def browse_library(kind: Literal["symbol", "footprint"], lib: str, filter: str = "", limit: int = 50, offset: int = 0) -> dict:
    """List the parts in one library alphabetically (optionally filtered by a substring). Page with offset; 'total' = count."""
    r = parts.browse(core.db, kind, lib, filter, max(1, min(limit, 100)), offset)
    for p in r["parts"]:
        p.pop("id", None)
    return r


def get_part_source(kind: Literal["symbol", "footprint"], lib: str, name: str, full: bool = False) -> dict:
    """Return the raw KiCad source of an existing symbol or footprint (use as a style example).
    Leave full=false (full=true is for internal pin checks only)."""
    return partlib.get_source(kind, lib, name, max_chars=10**8 if full else 20000)


def find_in_datasheet(datasheet: str, query: str) -> dict:
    """Find which pages of a datasheet mention something (e.g. 'pin configuration', 'land pattern', 'package outline').
    datasheet = path from search_parts or part of the file name."""
    return partlib.datasheet_find(datasheet, query)


def read_datasheet(datasheet: str, first_page: int = 1, last_page: int = 3) -> dict:
    """Read datasheet text for a page range (max 6 pages per call, layout preserved for tables)."""
    return partlib.datasheet_text(datasheet, first_page, last_page)


def fetch_datasheet(url: str, filename: str = "") -> dict:
    """Download a datasheet PDF from a URL into the datasheet library and index it."""
    dest = partlib.fetch_datasheet(url, filename)
    parts.index_datasheets(core.db, dest)
    return {"saved": dest, "file": os.path.basename(dest), "pages": partlib.datasheet_pages(dest)}


class Pin(BaseModel):
    number: str = Field(description="pin number as printed in the datasheet, e.g. '1', 'A3', 'EP'")
    name: str = Field(description="pin name from the datasheet, e.g. 'VDD', 'SDA', '~{RESET}' for active-low")
    type: str = Field("passive", description="power_in, power_out, input, output, bidirectional, tri_state, passive, "
                                              "open_collector, open_emitter, no_connect, unspecified")
    side: Optional[Literal["left", "right", "top", "bottom"]] = Field(None, description="optional; auto if omitted")
    hidden: bool = False


class Pad(BaseModel):
    number: str = Field(description="pad number matching the symbol pin number ('' for mounting holes)")
    x: float = Field(description="pad centre X in mm from part centre (+x right)")
    y: float = Field(description="pad centre Y in mm from part centre (+y DOWN)")
    w: float = Field(description="pad width in mm (X size before rotation)")
    h: float = Field(description="pad height in mm (Y size before rotation)")
    type: Literal["smd", "thru_hole", "np_thru_hole"] = "smd"
    shape: Literal["roundrect", "rect", "circle", "oval"] = "roundrect"
    drill: Optional[float] = Field(None, description="drill diameter mm (thru_hole / np_thru_hole)")
    rotation: float = 0


def create_symbol(lib: str, name: str, pins: List[Pin], reference: str = "U", value: str = "", footprint: str = "",
                  datasheet: str = "", description: str = "", keywords: str = "", mpn: str = "", manufacturer: str = "",
                  save: bool = False, overwrite: bool = False, include_source: bool = False) -> dict:
    """Create a KiCad schematic symbol from a pin list. The server lays it out, KiCad validates it.
    footprint = 'Lib:Footprint' to link. save=false checks only; save=true writes to library `lib`."""
    try:
        block, gen = partsgen.make_symbol(name, [p.model_dump() if hasattr(p, "model_dump") else dict(p) for p in pins],
                                          reference, value or name, footprint, datasheet, description, keywords, mpn, manufacturer)
    except ValueError as e:
        return {"ok": False, "errors": [str(e)]}
    res = partlib.save("symbol", lib, block, overwrite, core.db, core.now) if save else partlib.check("symbol", block)
    res["layout"] = gen
    return _clean(res, include_source)


def create_footprint(lib: str, name: str, pads: List[Pad], body_width_mm: Optional[float] = None,
                     body_height_mm: Optional[float] = None, description: str = "", tags: str = "",
                     save: bool = False, overwrite: bool = False, include_source: bool = False) -> dict:
    """Create a KiCad footprint from a pad list (land pattern). Courtyard, silkscreen, fab outline and pin-1
    marker are generated. save=false checks only; save=true writes to library `lib`."""
    try:
        text, gen = partsgen.make_footprint(name, [p.model_dump() if hasattr(p, "model_dump") else dict(p) for p in pads],
                                            description, tags, body_width_mm, body_height_mm)
    except ValueError as e:
        return {"ok": False, "errors": [str(e)]}
    if gen["problems"]:
        return {"ok": False, "errors": gen["problems"], "layout": gen}
    res = partlib.save("footprint", lib, text, overwrite, core.db, core.now) if save else partlib.check("footprint", text)
    res["layout"] = gen
    return _clean(res, include_source)


def check_part(kind: Literal["symbol", "footprint"], source: str) -> dict:
    """Validate raw KiCad S-expression source (a (symbol ...) block or a (footprint ...)) with KiCad. Advanced use."""
    return _clean(partlib.check(kind, source), False)


def save_part(kind: Literal["symbol", "footprint"], lib: str, source: str, overwrite: bool = False) -> dict:
    """Validate and save raw KiCad source into library `lib`. Prefer create_symbol/create_footprint."""
    return _clean(partlib.save(kind, lib, source, overwrite, core.db, core.now), False)


def reindex_parts() -> dict:
    """Re-scan libraries and datasheets (runs automatically after saves and every 6 h)."""
    parts.reindex(core.db, core.now)
    return parts.status()


TOOLS = [search_parts, list_libraries, browse_library, get_part_source, find_in_datasheet, read_datasheet, fetch_datasheet,
         create_symbol, create_footprint, check_part, save_part, reindex_parts]

# ------------------------------------------------------------------ MCP front door
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

mcp = MCPServer("clusterhub-parts", instructions=INSTRUCTIONS)
import functools as _ft, inspect as _insp, json as _json


def _passthrough(f):
    """Return exceptions to the model as {"error": "..."} instead of a bare 'Error executing tool'."""
    def _err(e):
        msg = {"error": f"{type(e).__name__}: {e}"[:500]}
        return _json.dumps(msg) if f.__annotations__.get("return") is str else msg
    if _insp.iscoroutinefunction(f):
        @_ft.wraps(f)
        async def aw(*a, **k):
            try:
                return await f(*a, **k)
            except Exception as e:
                return _err(e)
        return aw
    @_ft.wraps(f)
    def w(*a, **k):
        try:
            return f(*a, **k)
        except Exception as e:
            return _err(e)
    return w


# part_maker tools (v1.9, guarded)
try:
    from part_maker.server_tool import make_part, make_part_status, part_decisions, review_part  # noqa: E402
    TOOLS += [make_part, make_part_status, part_decisions, review_part]
    from part_maker.select import find_parts  # noqa: E402
    TOOLS += [find_parts]
except Exception as _pm_err:  # noqa: BLE001 - keep the parts server up without part_maker
    import sys as _pm_sys
    print(f"part_maker tools not loaded: {type(_pm_err).__name__}: {_pm_err}", file=_pm_sys.stderr)

# bom_pn v1 tool (guarded)
try:
    from part_maker.bom_pn import bom_parts  # noqa: E402
    TOOLS += [bom_parts]
except Exception as _bp_err:  # noqa: BLE001 - keep the parts server up without it
    import sys as _bp_sys
    print(f"bom_pn tool not loaded: {type(_bp_err).__name__}: {_bp_err}", file=_bp_sys.stderr)

TOOLS = [_passthrough(f) for f in TOOLS]

for fn in TOOLS:
    mcp.tool()(fn)


@mcp.prompt()
def new_part(mpn: str, datasheet_url: str = "") -> str:
    """Create a symbol + footprint for a part number from its datasheet."""
    return (f"Create a KiCad symbol and footprint for {mpn}." + (f" Datasheet: {datasheet_url}." if datasheet_url else "")
            + "\n\n" + INSTRUCTIONS)


mcp_app = mcp.streamable_http_app(streamable_http_path="/", host="0.0.0.0", stateless_http=True,
                                  transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))


@contextlib.asynccontextmanager
async def lifespan(_app):
    async with mcp.session_manager.run():
        yield

# ------------------------------------------------------------------ OpenAPI front door
app = FastAPI(title="ClusterHub parts tools", version="1.0", description=INSTRUCTIONS, lifespan=lifespan)


def _register(fn):
    sig = inspect.signature(fn)
    fields = {n: (p.annotation, ... if p.default is inspect.Parameter.empty else p.default) for n, p in sig.parameters.items()}
    Model = create_model(fn.__name__ + "_args", **fields)

    def handler(body: Model):  # type: ignore[valid-type]
        try:
            return fn(**{k: getattr(body, k) for k in fields})
        except (ValueError, FileNotFoundError, PermissionError) as e:
            return JSONResponse({"ok": False, "errors": [str(e)]}, 400)
    handler.__name__ = fn.__name__
    app.post("/" + fn.__name__, operation_id=fn.__name__, summary=(fn.__doc__ or "").split("\n")[0],
             description=fn.__doc__)(handler)


for fn in TOOLS:
    _register(fn)


@app.get("/health", include_in_schema=False)
def health():
    return {"ok": True, "kicad_runner": partlib.RUNNER, "write_dir": partlib.WRITE_DIR}


app.mount("/mcp", mcp_app)


class BearerAuth:
    """Pure ASGI (doesn't buffer MCP streams)."""
    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") == "/mcp":
            scope = dict(scope, path="/mcp/", raw_path=b"/mcp/")
        if scope["type"] == "http" and scope.get("method") == "OPTIONS":
            await self.inner(scope, receive, send)  # CORS preflight carries no token
            return
        if scope["type"] == "http" and scope.get("path") != "/health" and TOKEN:
            auth = dict(scope.get("headers") or []).get(b"authorization", b"").decode()
            if not secrets.compare_digest(auth.encode(), f"Bearer {TOKEN}".encode()):
                await JSONResponse({"error": "missing or bad bearer token"}, 401)(scope, receive, send)
                return
        await self.inner(scope, receive, send)


# Browser-side clients (Open WebUI user-level tool servers) need CORS
from starlette.middleware.cors import CORSMiddleware  # noqa: E402

app_with_auth = CORSMiddleware(BearerAuth(app), allow_origins=["*"], allow_methods=["*"],
                               allow_headers=["*"], expose_headers=["mcp-session-id", "Mcp-Session-Id"])

if __name__ == "__main__":
    uvicorn.run(app_with_auth, host="0.0.0.0", port=int(os.environ.get("AGENT_TOOLS_PORT", "8765")))
