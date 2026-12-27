"""Part library engine for the agent tools: datasheet reading, part source lookup, KiCad-validated create/save.

KiCad validation runs `kicad-cli sym|fp upgrade` + `export svg` (a real KiCad load/save/plot) inside the
kicad-ci Docker image (KICAD_RUNNER=docker, default) or a local kicad-cli (KICAD_RUNNER=local).
New parts are written to LIBS_WRITE_DIR (default: first PARTS_LIB_DIRS entry, e.g. the NAS kicad-libs folder).
"""
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

import parts
import partsgen

DATA = parts.DATA
WRITE_DIR = os.environ.get("LIBS_WRITE_DIR") or (parts.LIB_DIRS[0] if parts.LIB_DIRS else "")
RUNNER = os.environ.get("KICAD_RUNNER", "docker")
IMAGE = os.environ.get("KICAD_IMAGE", "kicad-ci:latest")
PREVIEW_DIR = os.path.join(DATA, "previews")
NAME_RE = re.compile(r"^[A-Za-z0-9_.+\-]+$")
_write_lock = threading.Lock()


# ------------------------------------------------------------------ datasheets
def datasheet_resolve(path_or_name):
    """Accept a full path from search results, or a bare filename / partial name."""
    p = (path_or_name or "").strip()
    if not p:
        raise ValueError("give a datasheet path or file name")
    try:
        full = parts.safe_path(p, parts.DS_DIRS)
        if os.path.isfile(full):
            return full
    except PermissionError:
        pass
    want = os.path.basename(p).lower().replace(".pdf", "")
    best = None
    for root in parts.DS_DIRS:
        for dp, _d, fs in os.walk(root):
            for f in fs:
                if f.lower().endswith(".pdf") and want in f.lower():
                    cand = os.path.join(dp, f)
                    if best is None or len(f) < len(os.path.basename(best)):
                        best = cand
    if not best:
        raise FileNotFoundError(f"no datasheet matching '{p}' - use search_parts or fetch_datasheet first")
    return best


def datasheet_pages(full):
    out = subprocess.run(["pdfinfo", full], capture_output=True, text=True, timeout=20).stdout
    m = re.search(r"^Pages:\s*(\d+)", out, re.M)
    return int(m.group(1)) if m else 0


def datasheet_text(path_or_name, first=1, last=None, max_chars=14000, layout=True):
    full = datasheet_resolve(path_or_name)
    n = datasheet_pages(full)
    first = max(1, int(first or 1)); last = min(int(last or first + 2), n or first + 2, first + 5)
    cmd = ["pdftotext", "-f", str(first), "-l", str(last), "-enc", "UTF-8"] + (["-layout"] if layout else []) + [full, "-"]
    txt = subprocess.run(cmd, capture_output=True, text=True, timeout=60).stdout
    pages = txt.split("\f")
    body = "\n".join(f"===== page {first + i} =====\n{re.sub(r'[ ]{3,}', '   ', pg).strip()}" for i, pg in enumerate(pages) if pg.strip())
    truncated = len(body) > max_chars
    return {"path": full, "file": os.path.basename(full), "total_pages": n, "first": first, "last": last,
            "truncated": truncated, "text": body[:max_chars]}


def datasheet_find(path_or_name, query, max_hits=12):
    full = datasheet_resolve(path_or_name)
    n = datasheet_pages(full)
    txt = subprocess.run(["pdftotext", "-enc", "UTF-8", "-layout", full, "-"], capture_output=True, text=True, timeout=120).stdout
    terms = [t.lower() for t in re.findall(r"[\w.+-]+", query or "") if len(t) > 1]
    if not terms:
        raise ValueError("query is empty")
    hits = []
    for i, pg in enumerate(txt.split("\f"), 1):
        low = pg.lower()
        score = sum(low.count(t) for t in terms)
        if score and all(t in low for t in terms[:3]):
            pos = min(low.find(t) for t in terms if t in low)
            snip = re.sub(r"\s+", " ", pg[max(0, pos - 120): pos + 220]).strip()
            hits.append({"page": i, "score": score, "snippet": snip})
    hits.sort(key=lambda h: -h["score"])
    return {"path": full, "file": os.path.basename(full), "total_pages": n, "query": query, "hits": hits[:max_hits]}


def fetch_datasheet(url, filename=""):
    import urllib.request
    if not re.match(r"^https?://", url or ""):
        raise ValueError("url must be http(s)")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (clusterhub datasheet fetcher)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read(60 * 1024 * 1024 + 1)
    if len(data) > 60 * 1024 * 1024:
        raise ValueError("larger than 60 MB")
    if not data.startswith(b"%PDF"):
        raise ValueError("that URL did not return a PDF (some vendor sites need a browser - download it manually)")
    name = filename or os.path.basename(url.split("?")[0]) or "datasheet.pdf"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    dest = parts.save_upload(name, data)
    return dest


# ------------------------------------------------------------------ library browsing
def _roots():
    roots = list(parts.LIB_DIRS)
    gl = os.path.join(DATA, "libs")
    if os.path.isdir(gl):
        roots += [os.path.join(gl, d) for d in os.listdir(gl)]
    return [r for r in roots if os.path.isdir(r)]


def list_libraries():
    syms, fps = [], []
    for root in _roots():
        for dp, dn, fs in os.walk(root):
            dn[:] = [d for d in dn if d not in (".git", ".backups")]
            for f in fs:
                if f.endswith(".kicad_sym"):
                    t = open(os.path.join(dp, f), encoding="utf-8", errors="replace").read()
                    syms.append({"lib": f[:-10], "symbols": len(_symbol_spans(t)), "path": os.path.join(dp, f),
                                 "writable": dp == WRITE_DIR})
            if dp.endswith(".pretty"):
                fps.append({"lib": os.path.basename(dp)[:-7], "footprints": sum(f.endswith(".kicad_mod") for f in fs),
                            "path": dp, "writable": os.path.dirname(dp) == WRITE_DIR})
    return {"write_dir": WRITE_DIR, "symbol_libs": sorted(syms, key=lambda x: x["lib"]),
            "footprint_libs": sorted(fps, key=lambda x: x["lib"])}


def _symbol_spans(text):
    """Top-level (symbol "NAME" ...) spans directly inside (kicad_symbol_lib ...) - string-aware."""
    spans, depth, start, state, name = [], 0, None, None, None
    for m in parts._TOK.finditer(text):
        t = m.group(0)
        if t == "(":
            depth += 1
            if depth == 2:
                start, state, name = m.start(), "kw", None
            continue
        if t == ")":
            if depth == 2 and name:
                spans.append((name, start, m.end()))
            if depth == 2:
                state = None
            depth -= 1
            continue
        if depth == 2:
            if state == "kw":
                state = "name" if t == "symbol" else None
            elif state == "name":
                name = t[1:-1] if t.startswith('"') else t
                state = None
    return spans


def _find_libs(lib, ext):
    """Every <lib><ext> across all roots, in priority order (custom first, then standard)."""
    hits = []
    for root in _roots():
        for dp, dn, fs in os.walk(root):
            dn[:] = [d for d in dn if d not in (".git", ".backups")]
            if ext == ".pretty" and os.path.basename(dp) == lib + ".pretty":
                hits.append(dp)
            if ext == ".kicad_sym" and lib + ".kicad_sym" in fs:
                hits.append(os.path.join(dp, lib + ".kicad_sym"))
    return hits


def _find_lib(lib, ext):
    hits = _find_libs(lib, ext)
    return hits[0] if hits else None


def get_source(kind, lib, name, max_chars=20000):
    if kind == "symbol":
        files = _find_libs(lib, ".kicad_sym")
        if not files:
            raise FileNotFoundError(f"symbol library '{lib}' not found")
        for f in files:
            t = open(f, encoding="utf-8", errors="replace").read()
            for n, a, b in _symbol_spans(t):
                if n == name:
                    full = t[a:b]
                    pin_src = full
                    m = re.search(r'\(extends\s+"([^"]+)"', full)
                    if m:  # derived symbol: pins live in the parent
                        for n2, a2, b2 in _symbol_spans(t):
                            if n2 == m.group(1):
                                pin_src = t[a2:b2]
                                break
                    pins = [{"number": num, "name": nm, "type": typ}
                            for typ, nm, num in re.findall(
                                r'\(pin\s+(\w+)\s+\w+.*?\(name\s+"([^"]*)".*?\(number\s+"([^"]*)"',
                                pin_src, re.S)]
                    return {"kind": kind, "lib": lib, "name": name, "path": f,
                            "pin_count": len(pins), "pins": pins,
                            "truncated": len(full) > max_chars, "full_chars": len(full),
                            "source": full[:max_chars]}
        raise FileNotFoundError(f"symbol '{name}' not in {lib} (searched: {', '.join(files)})")
    d = next((x for x in _find_libs(lib, ".pretty")
              if os.path.isfile(os.path.join(x, name + ".kicad_mod"))), None)
    if not d:
        raise FileNotFoundError(f"footprint '{lib}:{name}' not found")
    p = os.path.join(d, name + ".kicad_mod")
    return {"kind": kind, "lib": lib, "name": name, "path": p, "source": open(p, encoding="utf-8", errors="replace").read()[:max_chars]}


# ------------------------------------------------------------------ KiCad validation
def _run_kicad(workdir, script, timeout=120):
    if RUNNER == "docker":
        cmd = ["docker", "run", "--rm", "--network", "none", "-u", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/w",
               "-v", f"{workdir}:/w", "-w", "/w", IMAGE, "sh", "-c", script]
    elif RUNNER == "local":
        cmd = ["sh", "-c", script.replace("/w/", workdir + "/").replace("cd /w", f"cd {workdir}")]
    else:
        return None
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=workdir)
        return r.returncode, (r.stdout + r.stderr)[-4000:]
    except FileNotFoundError:
        return None
    except subprocess.TimeoutExpired:
        return 124, "KiCad check timed out"


def _summarise_symbol(block):
    tree = parts._sexpr(block)
    sym = tree[0] if tree and isinstance(tree[0], list) else tree
    pins = []

    def walk(n):
        for x in n:
            if isinstance(x, list) and x:
                if x[0] == "pin" and len(x) > 2:
                    nm = next((y[1] for y in x if isinstance(y, list) and y and y[0] == "name"), "?")
                    num = next((y[1] for y in x if isinstance(y, list) and y and y[0] == "number"), "?")
                    pins.append(f"{num}:{nm}({x[1]})")
                else:
                    walk(x)
    walk(sym)
    props = {x[1]: x[2] for x in sym if isinstance(x, list) and len(x) > 2 and x[0] == "property"}
    return {"name": sym[1] if len(sym) > 1 else "?", "pins": len(pins), "pin_list": pins,
            "fields": {k: v for k, v in props.items() if v and k not in ("ki_fp_filters",)}}


def _summarise_footprint(text):
    tree = parts._sexpr(text)
    fp = next((x for x in tree if isinstance(x, list) and x and x[0] in ("footprint", "module")), [])
    pads = [x for x in fp if isinstance(x, list) and x and x[0] == "pad"]
    layers = sorted({str(y[1]) for x in fp if isinstance(x, list) and x and x[0] in ("fp_line", "fp_rect", "fp_circle", "fp_poly", "fp_arc")
                     for y in x if isinstance(y, list) and y and y[0] == "layer"})
    nums = sorted({p[1] for p in pads if len(p) > 1 and p[1]}, key=lambda s: (len(s), s))
    return {"name": fp[1] if len(fp) > 1 else "?", "pads": len(pads), "pad_numbers": nums,
            "pad_types": sorted({p[2] for p in pads if len(p) > 2}), "graphic_layers": layers,
            "has_courtyard": any("CrtYd" in l or "Courtyard" in l for l in layers)}


def _symbol_blocks(content):
    content = content.strip()
    if content.startswith("(kicad_symbol_lib"):
        return [content[a:b] for _n, a, b in _symbol_spans(content)]
    wrapped = partsgen.wrap_symbol_lib([content])
    return [wrapped[a:b] for _n, a, b in _symbol_spans(wrapped)]


def check(kind, content, preview=True):
    """Validate with KiCad. Returns ok, errors, warnings, summary, normalized source, preview id."""
    errors, warnings = [], []
    content = (content or "").strip()
    if content.count("(") != content.count(")"):
        return {"ok": False, "errors": ["unbalanced parentheses - the S-expression is incomplete"], "warnings": []}
    work = tempfile.mkdtemp(prefix="kicheck-", dir=os.path.join(DATA, "tmp") if os.path.isdir(os.path.join(DATA, "tmp")) else None)
    os.chmod(work, 0o777)
    try:
        if kind == "symbol":
            blocks = _symbol_blocks(content)
            if not blocks:
                return {"ok": False, "errors": ['no (symbol "NAME" ...) found'], "warnings": []}
            names = [n for n, _a, _b in _symbol_spans(partsgen.wrap_symbol_lib(blocks))]
            open(os.path.join(work, "check.kicad_sym"), "w").write(partsgen.wrap_symbol_lib(blocks))
            script = ("set -e; cd /w; kicad-cli sym upgrade --force check.kicad_sym; "
                      "kicad-cli sym export svg -o svg check.kicad_sym; "
                      "for f in svg/*.svg; do rsvg-convert -w 900 -b white \"$f\" -o \"${f%.svg}.png\" 2>/dev/null || true; done")
            summ = [_summarise_symbol(b) for b in blocks]
        else:
            m = re.search(r'\((?:footprint|module)\s+"([^"]+)"', content)
            if not m:
                return {"ok": False, "errors": ['no (footprint "NAME" ...) found'], "warnings": []}
            names = [m.group(1)]
            os.makedirs(os.path.join(work, "check.pretty"))
            open(os.path.join(work, "check.pretty", names[0] + ".kicad_mod"), "w").write(content + "\n")
            script = ("set -e; cd /w; kicad-cli fp upgrade --force check.pretty; "
                      "kicad-cli fp export svg -o svg check.pretty; "
                      "for f in svg/*.svg; do rsvg-convert -w 900 -b black \"$f\" -o \"${f%.svg}.png\" 2>/dev/null || true; done")
            summ = [_summarise_footprint(content)]
            s = summ[0]
            if not s["has_courtyard"]:
                warnings.append("no courtyard (F.CrtYd) lines")
            if not s["pads"]:
                errors.append("footprint has no pads")
        res = _run_kicad(work, script)
        if res is None:
            warnings.append("KiCad not available for validation (structure-checked only)")
            norm = content
        else:
            rc, log = res
            if rc != 0:
                errors.append("KiCad rejected the part: " + " | ".join(l for l in log.splitlines() if l.strip())[-600:])
            if kind == "symbol":
                p = os.path.join(work, "check.kicad_sym")
                t = open(p, encoding="utf-8", errors="replace").read()
                norm = "\n".join(t[a:b] for _n, a, b in _symbol_spans(t)) or content
            else:
                p = os.path.join(work, "check.pretty", names[0] + ".kicad_mod")
                norm = open(p, encoding="utf-8", errors="replace").read() if os.path.isfile(p) else content
        pid = None
        pngs = sorted(f for f in (os.listdir(os.path.join(work, "svg")) if os.path.isdir(os.path.join(work, "svg")) else []) if f.endswith(".png"))
        if preview and pngs:
            os.makedirs(PREVIEW_DIR, exist_ok=True)
            pid = uuid.uuid4().hex[:12]
            shutil.copy(os.path.join(work, "svg", pngs[0]), os.path.join(PREVIEW_DIR, pid + ".png"))
            _prune_previews()
        return {"ok": not errors, "kind": kind, "names": names, "errors": errors, "warnings": warnings,
                "summary": summ, "normalized": norm, "preview_id": pid}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _prune_previews(keep_s=7 * 86400):
    now = time.time()
    for f in os.listdir(PREVIEW_DIR):
        p = os.path.join(PREVIEW_DIR, f)
        if now - os.path.getmtime(p) > keep_s:
            os.remove(p)


# ------------------------------------------------------------------ save
def _git_commit(path, msg):
    root = WRITE_DIR
    if os.path.isdir(os.path.join(root, ".git")):
        subprocess.run(["git", "-C", root, "add", "-A"], capture_output=True)
        subprocess.run(["git", "-C", root, "-c", "user.name=ClusterHub parts agent", "-c", "user.email=parts@cnat.local",
                        "commit", "-q", "-m", msg], capture_output=True)
        r = subprocess.run(["git", "-C", root, "push", "-q"], capture_output=True, text=True, timeout=60)
        return "committed + pushed" if r.returncode == 0 else "committed (push failed: " + r.stderr.strip()[:120] + ")"
    return None


def save(kind, lib, content, overwrite=False, db=None, now=None):
    if not WRITE_DIR:
        raise ValueError("no writable library folder (set PARTS_LIB_DIRS / LIBS_WRITE_DIR)")
    if not NAME_RE.match(lib or ""):
        raise ValueError("library name: letters, digits, _ . + - only (e.g. Powell_ICs)")
    _ext = ".kicad_sym" if kind == "symbol" else ".pretty"
    _wd = os.path.abspath(WRITE_DIR)
    _std = [x for x in _find_libs(lib, _ext) if not os.path.abspath(x).startswith(_wd + os.sep)]
    if _std:
        raise ValueError(f"'{lib}' is a standard KiCad library ({_std[0]}). "
                         f"Save custom parts to your own library instead, e.g. Powell_{lib}.")
    os.makedirs(WRITE_DIR, exist_ok=True)
    chk = check(kind, content)
    if not chk["ok"]:
        return {**chk, "saved": False}
    if kind == "symbol":  # reject runaway / repetition-loop symbols
        _txt = partsgen.wrap_symbol_lib(_symbol_blocks(chk["normalized"]))
        _errs = []
        for _n, _a, _b in _symbol_spans(_txt):
            _pins = re.findall(r'\(pin\s+\w+\s+\w+.*?\(name\s+"([^"]*)".*?\(number\s+"([^"]*)"',
                               _txt[_a:_b], re.S)
            _by_num, _by_name = {}, {}
            for _nm, _num in _pins:
                _by_num.setdefault(_num, set()).add(_nm)
                _by_name[_nm] = _by_name.get(_nm, 0) + 1
            _dups = sorted(k for k, v in _by_num.items() if len(v) > 1)
            if _dups:
                _errs.append(f"{_n}: pin numbers used for different pins: {_dups[:10]}")
            if len(_pins) > 16:
                _top = max(_by_name, key=_by_name.get)
                if _by_name[_top] > len(_pins) / 2:
                    _errs.append(f"{_n}: {_by_name[_top]} of {len(_pins)} pins are named {_top} - looks like "
                                 "a repetition loop. Take the pins from the datasheet pin table, one per pad.")
        if _errs:
            return {**chk, "ok": False, "saved": False, "errors": _errs}
    backups = os.path.join(WRITE_DIR, ".backups")
    os.makedirs(backups, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with _write_lock:
        if kind == "symbol":
            target = os.path.join(WRITE_DIR, lib + ".kicad_sym")
            existing = open(target, encoding="utf-8", errors="replace").read() if os.path.isfile(target) else ""
            spans = _symbol_spans(existing) if existing else []
            have = {n for n, _a, _b in spans}
            new_blocks = _symbol_blocks(chk["normalized"])
            new_names = [n for n, _a, _b in _symbol_spans(partsgen.wrap_symbol_lib(new_blocks))]
            clash = [n for n in new_names if n in have]
            if clash and not overwrite:
                return {**chk, "saved": False, "ok": False,
                        "errors": [f"{clash} already in {lib} - pass overwrite=true to replace"]}
            kept = [existing[a:b] for n, a, b in spans if n not in new_names]
            combined = partsgen.wrap_symbol_lib(kept + new_blocks)
            full = check("symbol", combined, preview=False)  # whole library must still load
            if not full["ok"]:
                return {**full, "saved": False}
            if existing:
                shutil.copy(target, os.path.join(backups, f"{lib}.kicad_sym.{stamp}"))
            text = partsgen.wrap_symbol_lib(_symbol_blocks(full["normalized"])) if full.get("normalized") else combined
            with open(target + ".tmp", "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(target + ".tmp", target)
            saved = [f"{lib}:{n}" for n in new_names]
        else:
            name = chk["names"][0]
            d = os.path.join(WRITE_DIR, lib + ".pretty")
            os.makedirs(d, exist_ok=True)
            target = os.path.join(d, name + ".kicad_mod")
            if os.path.isfile(target):
                if not overwrite:
                    return {**chk, "saved": False, "ok": False,
                            "errors": [f"{lib}:{name} already exists - pass overwrite=true to replace"]}
                shutil.copy(target, os.path.join(backups, f"{lib}.{name}.kicad_mod.{stamp}"))
            with open(target + ".tmp", "w", encoding="utf-8") as f:
                f.write(chk["normalized"])
            os.replace(target + ".tmp", target)
            saved = [f"{lib}:{name}"]
    git = _git_commit(target, f"parts agent: add/update {', '.join(saved)}")
    if db is not None:
        threading.Thread(target=parts.reindex, args=(db, now), daemon=True).start()
    return {**chk, "saved": True, "saved_as": saved, "file": target, "git": git,
            "note": "Add the library to KiCad once (Preferences > Manage Symbol/Footprint Libraries) pointing at this file/folder."}
