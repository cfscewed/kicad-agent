"""Part review page (cnat, port 8770): the fallback card for parts that could not be made automatically.

  GET  /                       recent part jobs
  GET  /review/{job}           card: datasheet link, editable pin table, footprint + dimensions, similar parts
  POST /review/{job}/rebuild   {pins, dims, save}  -> new job with your edits (save=true: approve and save)
  POST /review/{job}/swap      {to: "Lib:Symbol"}  -> the planner uses that part instead on the next run
  GET  /status/{job}           job JSON;   GET /datasheet/{job}  the PDF
A planner run that stopped on a part resumes from its cache when you run the same prompt again.
Run:  /opt/clusterhub/venv/bin/python -m uvicorn part_maker.review_app:app --host 0.0.0.0 --port 8770
"""
import glob
import html
import json
import os

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from . import VERSION
from . import server_tool as st

app = FastAPI(title="part_maker review", version=VERSION)
E = html.escape
TYPES = ["input", "output", "bidirectional", "tri_state", "passive", "free", "unspecified", "power_in", "power_out",
         "open_collector", "open_emitter", "no_connect"]
DIM_KEYS = [("D", "body length (y)"), ("E", "body width (x)"), ("e", "pitch"), ("b", "terminal width"),
            ("L", "terminal length"), ("D2", "exposed pad (y)"), ("E2", "exposed pad (x)")]

CSS = """body{font:14px system-ui,sans-serif;margin:20px;max-width:1200px;color:#222}
h1{font-size:20px}h2{font-size:16px;margin-top:22px;border-bottom:1px solid #ddd}
.b{display:inline-block;padding:2px 8px;border-radius:10px;font-weight:600;color:#fff}
.saved{background:#2e7d32}.review{background:#ef6c00}.failed{background:#c62828}.running,.queued{background:#1565c0}
table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:3px 6px;text-align:left;vertical-align:top}
input,select{font:inherit;padding:2px}input.n{width:70px}input.nm{width:150px}.miss{background:#fff3cd}
.err{color:#c62828}.warn{color:#8a5a00}.ok{color:#2e7d32}button{font:inherit;padding:6px 14px;margin:4px 6px 4px 0}
img{max-width:100%;border:1px solid #ddd;background:#111}.cols{display:flex;gap:20px;flex-wrap:wrap}.cols>div{flex:1;min-width:380px}
small{color:#666}"""


def _job(jid):
    try:
        return st.make_part_status(jid)
    except FileNotFoundError:
        raise HTTPException(404, f"no job {jid}")


def _similar(res):
    return res.get("similar") or st.similar_parts(res.get("mpn", ""), res.get("package_facts") or {})


@app.get("/", response_class=HTMLResponse)
def index():
    rows = []
    for p in sorted(glob.glob(os.path.join(st._jobs_dir(), "*.json")), key=os.path.getmtime, reverse=True)[:60]:
        if p.endswith("decisions.json"):
            continue
        try:
            j = json.load(open(p))
        except ValueError:
            continue
        r = j.get("result") or {}
        stt = r.get("status") or j.get("status")
        rows.append(f"<tr><td><a href='/review/{E(j['job'])}'>{E(j.get('mpn', ''))}</a></td>"
                    f"<td><span class='b {E(stt)}'>{E(stt)}</span></td><td>{E(r.get('footprint') or '')}</td>"
                    f"<td>{E('; '.join(map(str, ((r.get('summary') or {}).get('errors') or r.get('errors') or [])))[:160])}</td></tr>")
    dec = st.get_decisions()
    drows = "".join(f"<tr><td>{E(k)}</td><td>{E(v.get('action', ''))}</td><td>{E(v.get('symbol') or v.get('to') or '')}</td>"
                    f"<td>{E(v.get('time', ''))}</td></tr>" for k, v in dec.items())
    return (f"<html><head><title>part_maker review</title><style>{CSS}</style></head><body>"
            f"<h1>Part jobs <small>part_maker {VERSION}</small></h1><table><tr><th>part</th><th>status</th>"
            f"<th>footprint</th><th>errors</th></tr>{''.join(rows)}</table>"
            f"<h2>Decisions (read by the planner)</h2><table><tr><th>part</th><th>decision</th><th>use</th><th>when</th></tr>"
            f"{drows}</table></body></html>")


@app.get("/status/{jid}")
def status(jid: str):
    return JSONResponse(json.loads(json.dumps(_job(jid), default=str)))


@app.get("/datasheet/{jid}")
def datasheet(jid: str):
    r = (_job(jid).get("result") or {})
    p = r.get("datasheet_path")
    if not p or not os.path.isfile(p) or not p.lower().endswith(".pdf"):
        raise HTTPException(404, "no datasheet file for this job")
    return FileResponse(p, media_type="application/pdf")


@app.get("/review/{jid}", response_class=HTMLResponse)
def review(jid: str):
    j = _job(jid)
    r = j.get("result") or {}
    if j.get("status") != "done":
        return HTMLResponse(f"<html><head><meta http-equiv='refresh' content='3'><style>{CSS}</style></head><body>"
                            f"<h1>{E(j.get('mpn', ''))} <span class='b running'>{E(j.get('status'))}</span></h1>"
                            "This page refreshes until the job is done.</body></html>")
    s = r.get("summary") or {}
    stt = r.get("status", "?")
    pages = r.get("pages") or []
    ds = f"/datasheet/{E(jid)}#page={pages[0] if pages else 1}" if r.get("datasheet_path") else ""
    msgs = "".join(f"<li class='err'>{E(str(x))}</li>" for x in (s.get("errors") or []) + (r.get("errors") or []))
    msgs += "".join(f"<li class='warn'>{E(str(x))}</li>" for x in s.get("warnings") or [])
    # pin table
    prow = []
    for p in r.get("pins_full") or []:
        opts = "".join(f"<option{' selected' if t == p.get('type') else ''}>{t}</option>" for t in TYPES)
        prow.append(f"<tr><td><input class='n' value='{E(str(p.get('number')))}'></td>"
                    f"<td><input class='nm' value='{E(str(p.get('name')))}'></td><td><select>{opts}</select></td>"
                    f"<td>{E(str(p.get('ds_type', '')))}</td><td>{E(str(p.get('page', '')))}</td>"
                    f"<td><small>{E('; '.join(p.get('notes') or []))}</small></td>"
                    f"<td style='display:none'>{E(str(p.get('ds_number', '')))}</td>"
                    f"<td><button onclick='this.closest(\"tr\").remove()'>x</button></td></tr>")
    # dimensions
    dims = r.get("dims") or {}
    srcs = r.get("footprint_sources") or {}
    drow = []
    for k, label in DIM_KEYS:
        v = dims.get(k)
        cls = "" if v else " class='miss'"
        vals = [("" if v is None else f"{x:g}") for x in (v or (None, None, None))]
        drow.append(f"<tr{cls}><td>{k}</td><td>{label}</td>" + "".join(
            f"<td><input class='n' data-k='{k}' data-i='{i}' value='{vals[i]}'></td>" for i in range(3))
                    + f"<td><small>{E(srcs.get(k, 'missing - enter it from the package drawing'))}</small></td></tr>")
    pkg_links = " ".join(f"<a target='_blank' href='/datasheet/{E(jid)}#page={n}'>page {n}</a>"
                         for n in (r.get("package_pages") or [])[-3:]) if r.get("datasheet_path") else ""
    fchecks = "".join(f"<li class='{'ok' if c[1] else 'err'}'>{E(c[0])}: {E(str(c[2]))}</li>"
                      for c in r.get("footprint_checks") or [])
    sim = "".join(f"<tr><td>{E(x['ref'])}</td><td>{E(x.get('footprint') or '')}</td><td><small>{E(x['why'])}</small></td>"
                  f"<td><button onclick='swap(\"{E(x['ref'])}\")'>Swap to this</button></td></tr>" for x in _similar(r))
    imgs = "".join(f"<div><b>{t}</b><br><img src='{E(u)}'></div>" for t, u in
                   (("Symbol", r.get("preview_url")), ("Footprint", r.get("footprint_preview_url"))) if u)
    return HTMLResponse(f"""<html><head><title>{E(r.get('mpn', ''))} review</title><style>{CSS}</style></head><body>
<h1>{E(r.get('mpn', ''))} <span class='b {E(stt)}'>{E(stt)}</span> <small>confidence {E(str(r.get('confidence')))}</small></h1>
<p>Datasheet: {f"<a target='_blank' href='{ds}'>{E(r.get('datasheet', ''))}</a>" if ds else E(str(r.get('datasheet')))}
 <small>({E(str(r.get('datasheet_source', '')))}) - pin table on page {E(', '.join(map(str, pages)))}</small><br>
Report: <small>{E(str(r.get('report_file', '')))}</small></p>
<ul>{msgs}</ul><div class='cols'>{imgs}</div>
<h2>Pin table <small>(edit names, numbers or types; the symbol is rebuilt by code from this table)</small></h2>
<table id='pins'><tr><th>pin</th><th>name</th><th>type</th><th>datasheet type</th><th>page</th><th>notes</th><th></th></tr>
{''.join(prow)}</table><button onclick='addRow()'>Add pin</button>
<h2>Footprint <small>{E(str(r.get('footprint') or 'not built'))} - {E(str(r.get('footprint_status') or ''))}
 {E(str(r.get('footprint_reason') or ''))}</small></h2>
<p>Package drawing: {pkg_links or '-'} <small>IPC-7351B density B. Enter min / nom / max in mm (one value = nominal).</small></p>
<table id='dims'><tr><th></th><th></th><th>min</th><th>nom</th><th>max</th><th>source</th></tr>{''.join(drow)}</table>
<ul>{fchecks}</ul>
<h2>Similar parts in your libraries</h2><table>{sim or '<tr><td>none found</td></tr>'}</table>
<h2>Decide</h2>
<button onclick='rebuild(false)'>Rebuild and check (no save)</button>
<button onclick='rebuild(true)'><b>Approve and save</b></button> <span id='msg'></span>
<p><small>Approve saves the symbol and footprint to {E(j.get('lib') or 'Powell_Auto')} if every check passes (warnings allowed).
Then run the same prompt again: the planner finds the part and resumes from its cache.</small></p>
<script>
function addRow(){{const t=document.getElementById('pins');const r=t.rows[t.rows.length-1].cloneNode(true);
 r.querySelectorAll('input').forEach(i=>i.value='');t.appendChild(r);}}
function pins(){{return [...document.querySelectorAll('#pins tr')].slice(1).map(r=>({{number:r.cells[0].firstChild.value,
 name:r.cells[1].firstChild.value,type:r.cells[2].firstChild.value,ds_type:r.cells[3].textContent,
 ds_number:r.cells[6].textContent}})).filter(p=>p.number&&p.name);}}
function dims(){{const d={{}};document.querySelectorAll('#dims input').forEach(i=>{{if(i.value==='')return;
 (d[i.dataset.k]=d[i.dataset.k]||[null,null,null])[+i.dataset.i]=parseFloat(i.value);}});
 for(const k in d){{const v=d[k];if(v[1]===null)v[1]=v[0]!==null&&v[2]!==null?(v[0]+v[2])/2:(v[0]??v[2]);
 d[k]=(v[0]===null||v[2]===null)?v[1]:v;}}return d;}}
async function rebuild(save){{document.getElementById('msg').textContent='working...';
 const r=await fetch('/review/{E(jid)}/rebuild',{{method:'POST',headers:{{'Content-Type':'application/json'}},
 body:JSON.stringify({{pins:pins(),dims:dims(),save:save}})}});const j=await r.json();
 if(j.job)location.href='/review/'+j.job;else document.getElementById('msg').textContent=JSON.stringify(j);}}
async function swap(to){{if(!confirm('Use '+to+' instead of {E(r.get('mpn', ''))} on the next run?'))return;
 const r=await fetch('/review/{E(jid)}/swap',{{method:'POST',headers:{{'Content-Type':'application/json'}},
 body:JSON.stringify({{to:to}})}});document.getElementById('msg').textContent=(await r.json()).message;}}
</script></body></html>""")


@app.post("/review/{jid}/rebuild")
async def rebuild(jid: str, request: Request):
    j = _job(jid)
    body = await request.json()
    pins = body.get("pins") or None
    dims = {k: v for k, v in (body.get("dims") or {}).items() if k in dict(DIM_KEYS)}
    new = st.submit({"mpn": j["mpn"], "datasheet": (j.get("result") or {}).get("datasheet_path") or j.get("datasheet", ""),
                     "footprint": j.get("footprint", ""), "lib": j.get("lib") or "Powell_Auto",
                     "save": bool(body.get("save")), "approve": bool(body.get("save")), "overwrite": bool(body.get("save")),
                     "pins_override": pins, "dims_override": dims or None, "from_job": jid})
    return {"job": new}


@app.post("/review/{jid}/swap")
async def swap(jid: str, request: Request):
    j = _job(jid)
    to = (await request.json()).get("to", "")
    if ":" not in to:
        raise HTTPException(400, "give Lib:Symbol")
    st.set_decision(j["mpn"], {"action": "swap", "to": to, "job": jid})
    return {"message": f"saved: next run uses {to} instead of {j['mpn']}"}


@app.get("/health")
def health():
    return {"ok": True, "version": VERSION}


@app.get("/review", include_in_schema=False)
def _r():
    return RedirectResponse("/")
