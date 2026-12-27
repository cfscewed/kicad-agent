"""Parts search + datasheet library (SQLite FTS5 - no extra services).

Indexes
  - KiCad symbol libraries (*.kicad_sym): name, value, footprint, description, keywords, datasheet, MPN-ish fields
  - KiCad footprint libraries (*.pretty/*.kicad_mod): name, description, tags, pad count
  - Datasheet PDFs: filename, PDF title, text of the first pages (pdftotext)

Env:
  PARTS_LIB_DIRS=/path/a:/path/b         local folders to scan for KiCad libs
  PARTS_LIB_GIT="http://.../libs.git"     git repos cloned/pulled into $HUB_DATA/libs before indexing
  DATASHEET_DIRS=/mnt/nas/clusterhub/datasheets   (first one also receives uploads)
  BUILDS_DIR=/mnt/nas/clusterhub/kicad-outputs
"""
import os
import re
import subprocess
import threading
import time

DATA = os.environ.get("HUB_DATA", "/var/lib/clusterhub")
LIB_DIRS = [p for p in os.environ.get("PARTS_LIB_DIRS", "").split(":") if p]
LIB_GIT = os.environ.get("PARTS_LIB_GIT", "").split()
DS_DIRS = [p for p in os.environ.get("DATASHEET_DIRS", "/mnt/nas/clusterhub/datasheets").split(":") if p]
BUILDS_DIR = os.environ.get("BUILDS_DIR", "/mnt/nas/clusterhub/kicad-outputs")
PDF_PAGES = int(os.environ.get("DATASHEET_PAGES", "15"))

SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS parts_fts USING fts5(
  kind, name, lib, value, footprint, description, keywords, mpn, manufacturer, datasheet, path UNINDEXED,
  tokenize = "unicode61 tokenchars '-_.+/'");
CREATE VIRTUAL TABLE IF NOT EXISTS datasheets_fts USING fts5(
  filename, title, body, path UNINDEXED, tokenize = "unicode61 tokenchars '-_.+'");
CREATE TABLE IF NOT EXISTS datasheet_files(path TEXT PRIMARY KEY, mtime REAL, size INTEGER, pages INTEGER);
CREATE TABLE IF NOT EXISTS parts_meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS part_models(path TEXT PRIMARY KEY, ref TEXT, models INTEGER, first TEXT);
CREATE INDEX IF NOT EXISTS part_models_ref ON part_models(ref);
CREATE TABLE IF NOT EXISTS part_datasheets(
  sym_path TEXT, name TEXT, ds_path TEXT, url TEXT, source TEXT, ts INTEGER, PRIMARY KEY(sym_path, name));
"""
TRI_SCHEMA = "CREATE VIRTUAL TABLE IF NOT EXISTS parts_tri USING fts5(name, value, mpn, footprint, tokenize = 'trigram')"


def ensure_schema(c):
    c.executescript(SCHEMA)
    try:
        c.execute(TRI_SCHEMA)
        return True
    except Exception:  # noqa: BLE001  (SQLite < 3.34 has no trigram tokenizer)
        return False
_status = {"running": False, "last": None, "message": "not indexed yet"}
_lock = threading.Lock()


# ------------------------------------------------------------------ tiny s-expression reader
_TOK = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')


def _sexpr(text):
    stack, cur = [], []
    for m in _TOK.finditer(text):
        t = m.group(0)
        if t == "(":
            stack.append(cur); cur = []
        elif t == ")":
            done, cur = cur, stack.pop(); cur.append(done)
        else:
            cur.append(t[1:-1].replace('\\"', '"').replace("\\\\", "\\") if t.startswith('"') else t)
    return cur


def _props(node):
    return {x[1]: x[2] for x in node if isinstance(x, list) and len(x) >= 3 and x[0] == "property"}


MPN_KEYS = ("MPN", "Mfr_PN", "Manufacturer_Part_Number", "Part Number", "PartNumber", "MFR_PN", "MPN1", "LCSC")
MFR_KEYS = ("Manufacturer", "MFR", "Mfr", "Manufacturer_Name", "MF")


def parse_symbols(path):
    tree = _sexpr(open(path, encoding="utf-8", errors="replace").read())
    lib = os.path.splitext(os.path.basename(path))[0]
    root = next((x for x in tree if isinstance(x, list) and x and x[0] == "kicad_symbol_lib"), tree)
    out = []
    for sym in root:
        if not (isinstance(sym, list) and len(sym) > 1 and sym[0] == "symbol"):
            continue
        p = _props(sym)
        extends = next((x[1] for x in sym if isinstance(x, list) and x and x[0] == "extends"), "")
        out.append({
            "kind": "symbol", "name": sym[1], "lib": lib, "value": p.get("Value", ""), "footprint": p.get("Footprint", ""),
            "description": p.get("Description", p.get("ki_description", "")) + (f" (derived from {extends})" if extends else ""),
            "keywords": p.get("ki_keywords", p.get("Keywords", "")),
            "mpn": next((p[k] for k in MPN_KEYS if p.get(k)), ""),
            "manufacturer": next((p[k] for k in MFR_KEYS if p.get(k)), ""),
            "datasheet": p.get("Datasheet", "") if p.get("Datasheet", "") not in ("~", "") else "", "path": path})
    return out


def parse_footprint(path):
    txt = open(path, encoding="utf-8", errors="replace").read()
    tree = _sexpr(txt)
    root = next((x for x in tree if isinstance(x, list) and x and x[0] in ("footprint", "module")), [])
    get = lambda k: next((x[1] for x in root if isinstance(x, list) and len(x) > 1 and x[0] == k), "")  # noqa: E731
    pads = sum(1 for x in root if isinstance(x, list) and x and x[0] == "pad")
    models = [x[1] for x in root if isinstance(x, list) and len(x) > 1 and x[0] == "model"]
    lib = os.path.basename(os.path.dirname(path)).replace(".pretty", "")
    return {"kind": "footprint", "name": os.path.splitext(os.path.basename(path))[0], "lib": lib, "value": f"{pads} pads",
            "footprint": f"{lib}:{os.path.splitext(os.path.basename(path))[0]}", "description": get("descr"),
            "keywords": get("tags"), "mpn": "", "manufacturer": "", "datasheet": "", "path": path,
            "models": len(models), "model": models[0] if models else ""}


# ------------------------------------------------------------------ indexing
def _git_sync():
    msgs = []
    base = os.path.join(DATA, "libs")
    os.makedirs(base, exist_ok=True)
    for url in LIB_GIT:
        name = re.sub(r"\.git$", "", url.rstrip("/").split("/")[-1]) or "lib"
        dest = os.path.join(base, name)
        cmd = ["git", "-C", dest, "pull", "--ff-only", "-q"] if os.path.isdir(os.path.join(dest, ".git")) \
            else ["git", "clone", "-q", "--depth", "1", url, dest]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        msgs.append(f"{name}: {'ok' if r.returncode == 0 else r.stderr.strip()[:150]}")
    return [os.path.join(base, d) for d in os.listdir(base)], msgs


def index_libs(db):
    dirs, msgs = _git_sync() if LIB_GIT else ([], [])
    rows = []
    for root_dir in LIB_DIRS + dirs:
        for dirpath, dirnames, files in os.walk(root_dir):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            for fn in files:
                fp = os.path.join(dirpath, fn)
                try:
                    if fn.endswith(".kicad_sym"):
                        rows += parse_symbols(fp)
                    elif fn.endswith(".kicad_mod") and dirpath.endswith(".pretty"):
                        rows.append(parse_footprint(fp))
                except Exception as e:  # noqa: BLE001
                    msgs.append(f"{fn}: {e}")
    cols = ["kind", "name", "lib", "value", "footprint", "description", "keywords", "mpn", "manufacturer", "datasheet", "path"]
    with db() as c:
        ensure_schema(c)
        c.execute("DELETE FROM parts_fts")
        c.executemany(f"INSERT INTO parts_fts({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                      [[r[k] for k in cols] for r in rows])
        c.execute("DELETE FROM part_models")
        c.executemany("INSERT OR REPLACE INTO part_models VALUES(?,?,?,?)",
                      [(r["path"], r["footprint"], r["models"], r["model"]) for r in rows if r["kind"] == "footprint"])
        if ensure_schema(c):
            c.execute("DELETE FROM parts_tri")
            c.execute("INSERT INTO parts_tri(rowid, name, value, mpn, footprint) SELECT rowid, name, value, mpn, footprint FROM parts_fts")
    return len([r for r in rows if r["kind"] == "symbol"]), len([r for r in rows if r["kind"] == "footprint"]), msgs


def _pdf_text(path):
    try:
        t = subprocess.run(["pdftotext", "-l", str(PDF_PAGES), "-enc", "UTF-8", "-q", path, "-"],
                           capture_output=True, text=True, timeout=60).stdout
    except Exception:  # noqa: BLE001
        t = ""
    title, pages = "", 0
    try:
        info = subprocess.run(["pdfinfo", path], capture_output=True, text=True, timeout=20).stdout
        m = re.search(r"^Title:\s*(.+)$", info, re.M); title = m.group(1).strip() if m else ""
        m = re.search(r"^Pages:\s*(\d+)", info, re.M); pages = int(m.group(1)) if m else 0
    except Exception:  # noqa: BLE001
        pass
    return re.sub(r"\s+", " ", t)[:200000], title, pages


def index_datasheets(db, only=None):
    seen, added = set(), 0
    with db() as c:
        known = {r["path"]: r["mtime"] for r in c.execute("SELECT path, mtime FROM datasheet_files")}
    for root_dir in DS_DIRS:
        if not os.path.isdir(root_dir):
            continue
        for dirpath, _d, files in os.walk(root_dir):
            for fn in files:
                if not fn.lower().endswith(".pdf"):
                    continue
                fp = os.path.join(dirpath, fn)
                if only and fp != only:
                    seen.add(fp); continue
                seen.add(fp)
                st = os.stat(fp)
                if known.get(fp) == st.st_mtime:
                    continue
                body, title, pages = _pdf_text(fp)
                with db() as c:
                    c.execute("DELETE FROM datasheets_fts WHERE path=?", (fp,))
                    c.execute("INSERT INTO datasheets_fts(filename, title, body, path) VALUES(?,?,?,?)",
                              (os.path.splitext(fn)[0].replace("_", " "), title, body, fp))
                    c.execute("INSERT OR REPLACE INTO datasheet_files VALUES(?,?,?,?)", (fp, st.st_mtime, st.st_size, pages))
                added += 1
    if only is None:
        gone = [p for p in known if p not in seen]
        with db() as c:
            for p in gone:
                c.execute("DELETE FROM datasheets_fts WHERE path=?", (p,))
                c.execute("DELETE FROM datasheet_files WHERE path=?", (p,))
    with db() as c:
        total = c.execute("SELECT COUNT(*) FROM datasheet_files").fetchone()[0]
    return total, added


def reindex(db, now):
    with _lock:
        if _status["running"]:
            return False
        _status.update(running=True, message="indexing...")
    try:
        t0 = time.time()
        nsym, nfp, msgs = index_libs(db)
        nds, added = index_datasheets(db)
        msg = (f"{nsym} symbols, {nfp} footprints, {nds} datasheets ({added} new/changed) in {time.time() - t0:.0f}s"
               + (" · " + "; ".join(msgs[:5]) if msgs else ""))
        with _lock:
            _status.update(last=now(), message=msg)
    except Exception as e:  # noqa: BLE001
        with _lock:
            _status.update(message=f"index failed: {e}")
    finally:
        with _lock:
            _status["running"] = False
    return True


def start(db, now):
    with db() as c:
        ensure_schema(c)

    def loop():
        time.sleep(20)
        while True:
            reindex(db, now)
            time.sleep(6 * 3600)  # every 6 h (plus on demand / on upload)
    threading.Thread(target=loop, daemon=True).start()


def status():
    with _lock:
        return {**_status, "lib_dirs": LIB_DIRS, "lib_git": LIB_GIT, "datasheet_dirs": DS_DIRS,
                "datasheet_dirs_ok": [os.path.isdir(d) for d in DS_DIRS]}


# ------------------------------------------------------------------ search
def _fts_query(q):
    terms = re.findall(r'[\w.+/-]+', q)
    return " ".join(f'"{t}"*' for t in terms[:8])


PART_COLS = "p.rowid id, p.kind, p.name, p.lib, p.value, p.footprint, p.description, p.keywords, p.mpn, p.manufacturer, p.datasheet, p.path"


def _has_tri(c):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='parts_tri'").fetchone())


def _link_datasheets(c, rows):
    """Local datasheet per symbol (linked by the library check, else matched by MPN/value/name in the
    PDF filenames) + 3D model info: footprints carry their own, symbols that of their footprint."""
    refs = {r["footprint"] for r in rows if r.get("footprint")}
    fpm, fpp = {}, {}
    try:
        if refs:
            q = ",".join("?" * len(refs))
            for r in c.execute(f"SELECT path, ref, models, first FROM part_models WHERE ref IN ({q})", list(refs)):
                fpm.setdefault(r["ref"], dict(r)); fpp[r["path"]] = dict(r)
        linked = {(r["sym_path"], r["name"]): r["ds_path"] for r in c.execute(
            "SELECT sym_path, name, ds_path FROM part_datasheets WHERE name IN (%s)" % ",".join("?" * len(rows)),
            [r["name"] for r in rows])} if rows else {}
    except Exception:  # noqa: BLE001 - index made by an older version; fixed by the next re-index
        linked = {}
    for p in rows:
        m = fpp.get(p["path"]) if p["kind"] == "footprint" else fpm.get(p.get("footprint") or "")
        p["fp_path"] = m["path"] if m else None
        p["models"] = m["models"] if m else 0
        if p["kind"] != "symbol":
            continue
        p["local_datasheet"] = None
        hit = linked.get((p["path"], p["name"]))
        if hit and os.path.isfile(hit):
            p["local_datasheet"] = hit
            continue
        for key in dict.fromkeys(k for v in (p["mpn"], p["value"], p["name"]) for k in (v, (v or "").split("_")[0])):
            key = re.sub(r"[^A-Za-z0-9._+-]", "", key or "")
            if len(key) < 4 or not re.search(r"\d", key):
                continue
            hit = c.execute("SELECT path FROM datasheets_fts WHERE datasheets_fts MATCH ? LIMIT 1",
                            (f'filename:"{key}"*',)).fetchone()
            if hit:
                p["local_datasheet"] = hit["path"]; break


def search(db, q, kind="all", limit=50, offset=0):
    """Word-prefix match (bm25-ranked) UNION substring match (trigram) on name/value/MPN/footprint.
    Exact name > name starts-with > everything else. Returns totals for paging."""
    limit, offset = max(1, min(int(limit), 200)), max(0, int(offset))
    fq = _fts_query(q)
    terms = re.findall(r'[\w.+/-]+', q or "")
    tq = " AND ".join('"' + t.replace('"', '') + '"' for t in terms if len(t) >= 3)
    out = {"query": q, "parts": [], "parts_total": 0, "datasheets": [], "datasheets_total": 0, "offset": offset, "limit": limit}
    if not fq:
        return out
    with db() as c:
        if kind in ("all", "symbol", "footprint"):
            parts_sql = ["SELECT rowid, bm25(parts_fts, 1, 10, 2, 6, 2, 3, 3, 8, 2, 1) s FROM parts_fts WHERE parts_fts MATCH :fq"]
            if tq and _has_tri(c):
                parts_sql.append("SELECT rowid, 0.0 s FROM parts_tri WHERE parts_tri MATCH :tq")
            kf = " AND p.kind = :kind" if kind != "all" else ""
            cte = f"WITH hits AS ({' UNION ALL '.join(parts_sql)}), best AS (SELECT rowid, MIN(s) s FROM hits GROUP BY rowid)"
            frm = f" FROM best JOIN parts_fts p ON p.rowid = best.rowid WHERE 1=1{kf}"
            args = {"fq": fq, "tq": tq, "kind": kind, "q": (q or "").strip().lower(), "lim": limit, "off": offset}
            out["parts_total"] = c.execute(cte + " SELECT COUNT(*)" + frm, args).fetchone()[0]
            rows = c.execute(cte + f" SELECT {PART_COLS}, best.s score" + frm
                             + " ORDER BY CASE WHEN lower(p.name) = :q OR lower(p.mpn) = :q THEN 0"
                               " WHEN lower(p.name) LIKE :q || '%' OR lower(p.mpn) LIKE :q || '%' THEN 1 ELSE 2 END, best.s, p.name"
                               " LIMIT :lim OFFSET :off", args).fetchall()
            out["parts"] = [dict(r) for r in rows]
            _link_datasheets(c, out["parts"])
        if kind in ("all", "datasheet"):
            out["datasheets_total"] = c.execute("SELECT COUNT(*) FROM datasheets_fts WHERE datasheets_fts MATCH ?", (fq,)).fetchone()[0]
            out["datasheets"] = [dict(r) for r in c.execute(
                "SELECT filename, title, path, snippet(datasheets_fts, 2, '[', ']', ' … ', 18) snip, "
                "bm25(datasheets_fts, 10, 5, 1) score FROM datasheets_fts WHERE datasheets_fts MATCH ? ORDER BY score LIMIT ? OFFSET ?",
                (fq, limit, offset))]
    return out


def libraries(db, kind="all", q=""):
    """Every indexed library with its part count (from the index - fast)."""
    sql = "SELECT kind, lib, COUNT(*) n, MIN(path) path FROM parts_fts"
    where, args = [], []
    if kind in ("symbol", "footprint"):
        where.append("kind = ?"); args.append(kind)
    if q:
        where.append("lib LIKE ?"); args.append(f"%{q}%")
    sql += (" WHERE " + " AND ".join(where) if where else "") + " GROUP BY kind, lib ORDER BY lib, kind"
    with db() as c:
        rows = [dict(r) for r in c.execute(sql, args)]
    for r in rows:
        path = r.pop("path")
        r["source"] = path.rsplit("/", 2)[0] if r["kind"] == "footprint" else os.path.dirname(path)
    return {"libraries": rows, "symbol_libs": sum(r["kind"] == "symbol" for r in rows),
            "footprint_libs": sum(r["kind"] == "footprint" for r in rows),
            "symbols": sum(r["n"] for r in rows if r["kind"] == "symbol"),
            "footprints": sum(r["n"] for r in rows if r["kind"] == "footprint")}


def browse(db, kind, lib, q="", limit=100, offset=0):
    """List one library's parts alphabetically, optionally filtered by a substring."""
    limit, offset = max(1, min(int(limit), 500)), max(0, int(offset))
    where, args = "p.kind = ? AND p.lib = ?", [kind, lib]
    if q:
        where += " AND (p.name LIKE ? OR p.value LIKE ? OR p.mpn LIKE ? OR p.description LIKE ? OR p.keywords LIKE ?)"
        args += [f"%{q}%"] * 5
    with db() as c:
        total = c.execute(f"SELECT COUNT(*) FROM parts_fts p WHERE {where}", args).fetchone()[0]
        rows = [dict(r) for r in c.execute(f"SELECT {PART_COLS} FROM parts_fts p WHERE {where} ORDER BY p.name LIMIT ? OFFSET ?",
                                           args + [limit, offset])]
        _link_datasheets(c, rows)
    return {"kind": kind, "lib": lib, "filter": q, "total": total, "offset": offset, "limit": limit, "parts": rows}


def safe_path(rel, roots):
    """Resolve a path and make sure it's inside one of the allowed roots."""
    full = os.path.realpath(rel if os.path.isabs(rel) else os.path.join(roots[0], rel))
    for r in roots:
        rr = os.path.realpath(r)
        if full == rr or full.startswith(rr + os.sep):
            return full
    raise PermissionError("outside allowed folders")


def save_upload(filename, data):
    if not DS_DIRS:
        raise ValueError("DATASHEET_DIRS not set")
    name = re.sub(r"[^A-Za-z0-9._ +()-]", "_", os.path.basename(filename))
    if not name.lower().endswith(".pdf"):
        raise ValueError("only PDF files")
    if not data.startswith(b"%PDF"):
        raise ValueError("not a PDF")
    os.makedirs(DS_DIRS[0], exist_ok=True)
    dest = safe_path(name, DS_DIRS[:1])
    with open(dest, "wb") as f:
        f.write(data)
    return dest


def builds():
    """List KiCad CI outputs: BUILDS_DIR/<owner>/<repo>/<run>/..."""
    out = []
    if not os.path.isdir(BUILDS_DIR):
        return out
    for dirpath, dirnames, files in os.walk(BUILDS_DIR):
        if "SUMMARY.md" in files:
            rel = os.path.relpath(dirpath, BUILDS_DIR)
            summ = open(os.path.join(dirpath, "SUMMARY.md"), errors="replace").read()
            out.append({"path": rel, "mtime": os.path.getmtime(os.path.join(dirpath, "SUMMARY.md")),
                        "status": "fail" if "RESULT: FAIL" in summ else "pass" if "RESULT: PASS" in summ else "unknown",
                        "files": sorted(os.path.relpath(os.path.join(dp, f), dirpath)
                                        for dp, _d, fs in os.walk(dirpath) for f in fs)[:200],
                        "summary": summ[:4000]})
            dirnames[:] = []
    return sorted(out, key=lambda b: -b["mtime"])[:100]
