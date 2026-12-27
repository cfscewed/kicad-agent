"""Library check: give every footprint on the NAS a 3D model and every symbol a stored, linked datasheet.

3D models, per footprint with no model (or a model that can't be found):
  1. same name as a KiCad standard footprint      -> copy that footprint's (model ...) reference
  2. close standard match (same package, same dimensions/pitch tokens, same pad count) -> its model
  3. broken path, but the file exists elsewhere on the NAS or as a standard model -> fix the path
  4. otherwise (if enabled) generate a simple body (box over the fab outline + terminals) as WRL into
     OWN_3D_DIR/<lib>.3dshapes/ and reference it as ${CLUSTERHUB_3DMODELS}/... (add CLUSTERHUB_3DMODELS
     in desktop KiCad: Preferences > Configure Paths, pointing at the NAS 3dmodels folder)
Datasheets, per symbol (power symbols skipped):
  1. already linked / a PDF in the datasheet folder whose name matches the MPN, value or name -> link it
  2. the symbol's Datasheet field is a URL -> download the PDF to the NAS datasheet folder and link it
  3. no URL -> look the MPN up on DigiKey (DIGIKEY_CLIENT_ID/SECRET) and/or Mouser (MOUSER_API_KEY), download,
     link, and write the URL into the symbol's empty Datasheet field
Scan is a dry run; Apply writes. Every changed file is backed up to <library folder>/.backups first and
committed if the folder is a git repo; the index is rebuilt afterwards.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import models3d
import parts

_nas = [d for d in parts.LIB_DIRS if d.startswith("/mnt/")]
ENRICH_DIRS = [p for p in os.environ.get("ENRICH_DIRS", "").split(":") if p] or _nas or \
    [os.environ.get("LIBS_WRITE_DIR") or (parts.LIB_DIRS[0] if parts.LIB_DIRS else "")]
ENRICH_DIRS = [d for d in ENRICH_DIRS if d]
STD_FP_DIRS = [p for p in os.environ.get("STD_FP_DIRS", "").split(":") if p] or \
    [d for d in parts.LIB_DIRS if d not in ENRICH_DIRS] + ["/usr/share/kicad/footprints"]
MOUSER_KEY = os.environ.get("MOUSER_API_KEY", "")
DK_ID, DK_SECRET = os.environ.get("DIGIKEY_CLIENT_ID", ""), os.environ.get("DIGIKEY_CLIENT_SECRET", "")
STD_VAR = os.environ.get("STD_MODEL_VAR", "KICAD9_3DMODEL_DIR")   # what desktop KiCad 9 defines
UA = "Mozilla/5.0 (X11; Linux aarch64) ClusterHub/1.0 datasheet fetcher"

_job = {"running": False, "stop": False, "apply": False, "started": None, "finished": None, "phase": "",
        "done": 0, "total": 0, "results": [], "summary": {}, "error": None, "options": {}}
_lock = threading.Lock()


def status(limit=3000, only=None):
    with _lock:
        res = _job["results"]
        if only:
            res = [r for r in res if r["status"] == only or r["action"].startswith(only)]
        return {**{k: v for k, v in _job.items() if k != "results"}, "results": res[-limit:], "result_count": len(_job["results"]),
                "providers": {"digikey": bool(DK_ID and DK_SECRET), "mouser": bool(MOUSER_KEY)},
                "dirs": ENRICH_DIRS, "std_dirs": STD_FP_DIRS, "own_3d_dir": models3d.OWN_DIR,
                "datasheet_dir": parts.DS_DIRS[0] if parts.DS_DIRS else None}


def _add(kind, lib, name, action, detail="", st="plan", path=""):
    with _lock:
        _job["results"].append({"kind": kind, "lib": lib, "name": name, "action": action, "detail": detail,
                                "status": st, "path": path})
        _job["summary"][action] = _job["summary"].get(action, 0) + 1


# ------------------------------------------------------------------ s-expression text helpers
def _top_blocks(text, keyword):
    """(start, end) of each depth-2 '(keyword ...)' block - string-aware, keeps the original formatting."""
    out, depth, start, want = [], 0, None, False
    for m in parts._TOK.finditer(text):
        t = m.group(0)
        if t == "(":
            depth += 1
            if depth == 2:
                start, want = m.start(), None
            continue
        if t == ")":
            if depth == 2 and want:
                out.append((start, m.end()))
            depth -= 1
            continue
        if depth == 2 and want is None:
            want = t == keyword
    return out


def _balanced(text):
    depth = 0
    for m in parts._TOK.finditer(text):
        depth += {"(": 1, ")": -1}.get(m.group(0), 0)
        if depth < 0:
            return False
    return depth == 0


def _backup(path, root):
    b = os.path.join(root, ".backups")
    os.makedirs(b, exist_ok=True)
    rel = os.path.relpath(path, root).replace(os.sep, ".")
    shutil.copy(path, os.path.join(b, f"{rel}.{time.strftime('%Y%m%d-%H%M%S')}"))


def _write(path, text):
    if not _balanced(text):
        raise RuntimeError("edit would unbalance the file - skipped")
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


def _root_of(path):
    return next((d for d in ENRICH_DIRS if os.path.realpath(path).startswith(os.path.realpath(d) + os.sep)), os.path.dirname(path))


# ------------------------------------------------------------------ standard footprint index
_TOKEN_KEEP = re.compile(r"\d|^(vertical|horizontal|1ep|ep|thermalvias|handsolder|smd|tht|lshape|wide)$", re.I)


def _key(name):
    toks = name.split("_")
    fam = toks[0].lower()
    rest = {t.lower() for t in toks[1:] if _TOKEN_KEEP.search(t)}
    rest -= {"handsolder", "thermalvias"}        # land-pattern variants share the same body
    return fam, rest


def _pad_numbers(text):
    return {m.group(1) for m in re.finditer(r'\(pad\s+"([^"]*)"', text)} - {""}


def build_std_index():
    idx, byname_ci, models_seen = {}, {}, set()
    for root in STD_FP_DIRS:
        if not os.path.isdir(root):
            continue
        for dp, dn, fs in os.walk(root):
            dn[:] = [d for d in dn if d not in (".git", ".backups")]
            if not dp.endswith(".pretty"):
                continue
            for f in fs:
                if not f.endswith(".kicad_mod"):
                    continue
                p = os.path.join(dp, f)
                try:
                    t = open(p, encoding="utf-8", errors="replace").read()
                except OSError:
                    continue
                blocks = [t[a:b] for a, b in _top_blocks(t, "model")]
                if not blocks:
                    continue
                name = f[:-10]
                rec = {"name": name, "lib": os.path.basename(dp)[:-7], "path": p, "models": blocks,
                       "pads": len(_pad_numbers(t)), "key": _key(name)}
                idx.setdefault(name, rec)
                byname_ci.setdefault(name.lower(), rec)
                for b in blocks:
                    m = re.match(r'\(model\s+"?([^"\s)]+)', b)
                    if m:
                        models_seen.add(os.path.basename(m.group(1)).rsplit(".", 1)[0].lower())
    fam = {}
    for rec in idx.values():
        fam.setdefault(rec["key"][0], []).append(rec)
    return {"names": idx, "ci": byname_ci, "family": fam, "model_basenames": models_seen}


def best_match(name, pads, std):
    if name in std["names"]:
        return std["names"][name], "same name"
    if name.lower() in std["ci"]:
        return std["ci"][name.lower()], "same name (case differs)"
    fam, toks = _key(name)
    dims = {t for t in toks if re.match(r"^\d+(\.\d+)?x\d+(\.\d+)?mm$", t)}
    best, score = None, 0.0
    for rec in std["family"].get(fam, []):
        if rec["pads"] and pads and abs(rec["pads"] - pads) > (1 if "1ep" in toks or "ep" in " ".join(toks) else 0):
            continue
        if dims and not dims <= rec["key"][1]:
            continue
        u = toks | rec["key"][1]
        s = len(toks & rec["key"][1]) / len(u) if u else 1.0
        if s > score or (s == score and best and len(rec["name"]) < len(best["name"])):
            best, score = rec, s
    if best and score >= 0.6:
        return best, f"closest standard footprint ({score:.0%} match)"
    return None, ""


# ------------------------------------------------------------------ 3D models
def _model_ok(mpath, fp_path, std, apply):
    if models3d.STD_VAR_RE.match(mpath):
        base = os.path.basename(mpath).rsplit(".", 1)[0].lower()
        if base in std["model_basenames"]:
            return True
        if apply:   # not referenced by any standard footprint we know - check the model library itself
            try:
                return bool(models3d.resolve_model(mpath, fp_path, download=True)[0])
            except Exception:  # noqa: BLE001
                return False
        return None   # unknown until apply
    return bool(models3d.resolve_model(mpath, fp_path, download=False)[0])


def _find_on_nas(basename):
    for root in ENRICH_DIRS + [models3d.OWN_DIR]:
        for dp, dn, fs in os.walk(root):
            dn[:] = [d for d in dn if d not in (".git", ".backups")]
            for f in fs:
                if f.lower().rsplit(".", 1)[0] == basename.lower() and f.lower().endswith((".wrl", ".step", ".stp")):
                    return os.path.join(dp, f)
    return None


def _std_path(block):
    """Re-point a standard model reference at ${KICAD9_3DMODEL_DIR} (older libs say KICAD6/7/8 or KISYS3DMOD)."""
    return re.sub(r'^\(model\s+(?:"((?:[^"\\]|\\.)*)"|([^\s)]+))',
                  lambda m: '(model "%s"' % models3d.STD_VAR_RE.sub("${%s}/" % STD_VAR, m.group(1) or m.group(2)), block, count=1)


def _model_line(path):
    return f'  (model "{path}"\n    (offset (xyz 0 0 0))\n    (scale (xyz 1 1 1))\n    (rotate (xyz 0 0 0))\n  )\n'


def _insert_models(text, blocks):
    end = text.rstrip().rfind(")")
    add = "".join(b if b.endswith("\n") else ("  " + b.strip() + "\n") for b in blocks)
    return text[:end].rstrip() + "\n" + add + text[end:]


def do_models(path, std, opts, apply):
    lib = os.path.basename(os.path.dirname(path))[:-7]
    name = os.path.basename(path)[:-10]
    text = open(path, encoding="utf-8", errors="replace").read()
    spans = _top_blocks(text, "model")
    new_text, action, detail = None, None, ""
    if spans:
        broken, unverified = [], []
        for a, b in spans:
            m = re.match(r'\(model\s+(?:"((?:[^"\\]|\\.)*)"|([^\s)]+))', text[a:b])
            mp = (m.group(1) or m.group(2)) if m else ""
            ok = _model_ok(mp, path, std, apply)
            if ok is False:
                broken.append((a, b, mp))
            elif ok is None:
                unverified.append(mp)
        if not broken:
            if unverified:
                _add("footprint", lib, name, "model: unverified", f"{unverified[0]} - checked against KiCad's library on Apply", "ok", path)
            else:
                _add("footprint", lib, name, "model: ok", "", "ok", path)
            return
        # try to repair each broken reference
        new_text = text
        for a, b, mp in reversed(broken):
            base = os.path.basename(mp).rsplit(".", 1)[0]
            fix = None
            if base.lower() in std["model_basenames"]:
                rec = next((r for r in std["names"].values() if any(base.lower() in blk.lower() for blk in r["models"])), None)
                if rec:
                    m2 = re.match(r'\(model\s+"?([^"\s)]+)', rec["models"][0])
                    fix = models3d.STD_VAR_RE.sub("${%s}/" % STD_VAR, m2.group(1))
                    detail = f"standard model {os.path.basename(fix)}"
            if not fix:
                f = _find_on_nas(base)
                if f:
                    rel = f"{lib}.3dshapes/{os.path.basename(f)}"
                    dest = os.path.join(models3d.OWN_DIR, rel)
                    if apply and os.path.realpath(f) != os.path.realpath(dest):
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        shutil.copy(f, dest)
                    fix, detail = "${%s}/%s" % (models3d.OWN_VAR, rel), f"found {f}"
            if fix:
                blk = text[a:b]
                blk2 = re.sub(r'^\(model\s+(?:"(?:[^"\\]|\\.)*"|[^\s)]+)', f'(model "{fix}"', blk, count=1)
                new_text = new_text[:a] + blk2 + new_text[b:]
                action = "model: path fixed"
            else:
                _add("footprint", lib, name, "model: broken", f"{mp} not found anywhere", "error", path)
        if not action:
            return
    else:
        rec, why = best_match(name, len(_pad_numbers(text)), std)
        if rec:
            blocks = [_std_path(b) for b in rec["models"]]
            new_text, action = _insert_models(text, blocks), "model: standard"
            detail = f"{why}: {rec['lib']}:{rec['name']}"
        elif opts.get("generate", True):
            geom = models3d.footprint_geometry(path)
            if not geom["pads"]:
                _add("footprint", lib, name, "model: skipped", "no pads (logo / mechanical?)", "ok", path)
                return
            wrl, h = models3d.generated_wrl(geom, name)
            rel = f"{lib}.3dshapes/{name}.wrl"
            if apply:
                dest = os.path.join(models3d.OWN_DIR, rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "w") as f:
                    f.write(wrl)
            new_text = _insert_models(text, [_model_line("${%s}/%s" % (models3d.OWN_VAR, rel))])
            action, detail = "model: generated", f"placeholder body, {h:g} mm tall -> {rel}"
        else:
            _add("footprint", lib, name, "model: none found", "no standard match (generation off)", "error", path)
            return
    if apply:
        try:
            _backup(path, _root_of(path))
            _write(path, new_text)
            _add("footprint", lib, name, action, detail, "done", path)
        except Exception as e:  # noqa: BLE001
            _add("footprint", lib, name, action, f"{detail} - FAILED: {e}", "error", path)
    else:
        _add("footprint", lib, name, action, detail, "plan", path)


# ------------------------------------------------------------------ datasheet providers
_dk = {"token": None, "exp": 0}


def _http_json(url, data=None, headers=None, method=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})}, method=method)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def digikey(mpn):
    if not (DK_ID and DK_SECRET):
        return None
    if time.time() > _dk["exp"] - 60:
        tok = _http_json("https://api.digikey.com/v1/oauth2/token", urllib.parse.urlencode(
            {"client_id": DK_ID, "client_secret": DK_SECRET, "grant_type": "client_credentials"}).encode(),
            {"Content-Type": "application/x-www-form-urlencoded"})
        _dk.update(token=tok["access_token"], exp=time.time() + int(tok.get("expires_in", 600)))
    h = {"Authorization": f"Bearer {_dk['token']}", "X-DIGIKEY-Client-Id": DK_ID, "X-DIGIKEY-Locale-Site": "US",
         "X-DIGIKEY-Locale-Language": "en", "X-DIGIKEY-Locale-Currency": "USD"}
    try:
        p = _http_json(f"https://api.digikey.com/products/v4/search/{urllib.parse.quote(mpn, safe='')}/productdetails", headers=h).get("Product") or {}
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        r = _http_json("https://api.digikey.com/products/v4/search/keyword", json.dumps({"Keywords": mpn, "Limit": 5}).encode(),
                       {**h, "Content-Type": "application/json"})
        cands = (r.get("ExactMatches") or []) + (r.get("Products") or [])
        p = next((c for c in cands if (c.get("ManufacturerProductNumber") or "").lower() == mpn.lower()), None) or {}
    url = p.get("DatasheetUrl") or ""
    if url.startswith("//"):
        url = "https:" + url
    return {"url": url, "mpn": p.get("ManufacturerProductNumber"), "mfr": (p.get("Manufacturer") or {}).get("Name"),
            "source": "DigiKey"} if url else None


def mouser(mpn):
    if not MOUSER_KEY:
        return None
    r = _http_json(f"https://api.mouser.com/api/v1/search/partnumber?apiKey={MOUSER_KEY}",
                   json.dumps({"SearchByPartRequest": {"mouserPartNumber": mpn, "partSearchOptions": "Exact"}}).encode(),
                   {"Content-Type": "application/json", "Accept": "application/json"})
    if r.get("Errors"):
        raise RuntimeError("Mouser: " + "; ".join(e.get("Message", "") for e in r["Errors"])[:200])
    found = (r.get("SearchResults") or {}).get("Parts") or []
    p = next((x for x in found if (x.get("ManufacturerPartNumber") or "").lower() == mpn.lower() and x.get("DataSheetUrl")), None) \
        or next((x for x in found if x.get("DataSheetUrl")), None)
    time.sleep(2.1)   # Mouser: 30 calls/min
    return {"url": p["DataSheetUrl"], "mpn": p.get("ManufacturerPartNumber"), "mfr": p.get("Manufacturer"),
            "source": "Mouser"} if p else None


GENERIC = re.compile(r"^(R|C|L|D|LED|Q|F|J|SW|TP|K|U|Y|FB|Conn|Jumper|MountingHole|TestPoint|Fiducial|Crystal|"
                     r"Ferrite|Fuse|Battery|Speaker|Buzzer|Antenna|NetTie|SolderJumper|Logo|GND|VCC|PWR|Thermistor|"
                     r"Varistor|Polyfuse|Transformer|Opamp|Comparator|Resonator)(_|$)", re.I)
PASSIVE_VAL = re.compile(r"^\d+(\.\d+)?\s*[pnuµmkKMGR]?(F|H|Ω|ohm|R)?\d*$", re.I)


def mpn_candidate(sym):
    for v in (sym.get("mpn"), sym.get("value"), sym.get("name")):
        v = (v or "").strip()
        if not v or GENERIC.match(v) or PASSIVE_VAL.match(v) or len(v) < 4:
            continue
        if re.search(r"\d", v) and len(re.findall(r"[A-Za-z]", v)) >= 2 and re.match(r"^[A-Za-z0-9][A-Za-z0-9\-_.+/#,]*$", v):
            return v
    return None


def _download_pdf(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/pdf,*/*"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read(60 * 1024 * 1024 + 1)
    if not data.startswith(b"%PDF"):
        raise RuntimeError("site returned a web page, not a PDF (download it in a browser and drop it on the Parts page)")
    return data


def _link(db, sym_path, name, ds_path, url, source):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO part_datasheets VALUES(?,?,?,?,?,?)",
                  (sym_path, name, ds_path, url, source, int(time.time())))


def _keys(sym):
    """MPN, value, name - and each without a trailing _PACKAGE suffix (LD1117S33TR_SOT223 -> LD1117S33TR)."""
    out = []
    for k in (sym.get("mpn"), sym.get("value"), sym.get("name")):
        for v in (k, (k or "").split("_")[0]):
            if v and v not in out:
                out.append(v)
    return out


def _local_match(db, sym):
    with db() as c:
        r = c.execute("SELECT ds_path FROM part_datasheets WHERE sym_path=? AND name=?", (sym["path"], sym["name"])).fetchone()
        if r and os.path.isfile(r["ds_path"]):
            return r["ds_path"], "linked"
        for key in _keys(sym):
            key = re.sub(r"[^A-Za-z0-9._+-]", "", key or "")
            if len(key) < 4 or not re.search(r"\d", key):
                continue
            hit = c.execute("SELECT path FROM datasheets_fts WHERE datasheets_fts MATCH ? LIMIT 1", (f'filename:"{key}"*',)).fetchone()
            if hit:
                return hit["path"], "match"
    return None, None


def _safe_name(s):
    return re.sub(r"[^A-Za-z0-9._+-]", "_", s).strip("_")[:80] or "datasheet"


def do_datasheets(db, sym_file, syms, apply, field_edits):
    lib = os.path.basename(sym_file)[:-10]
    for s in syms:
        if _job["stop"]:
            return
        with _lock:
            _job["done"] += 1
        if s.get("reference", "").startswith("#") or s.get("power"):
            continue
        local, how = _local_match(db, s)
        if local:
            if how == "match" and apply:
                _link(db, s["path"], s["name"], local, s.get("datasheet") or "", "filename match")
            _add("symbol", lib, s["name"], "datasheet: ok" if how == "linked" else "datasheet: link local",
                 os.path.basename(local), "ok" if how == "linked" else ("done" if apply else "plan"), s["path"])
            continue
        url, src, mpn = s.get("datasheet") or "", "symbol field", mpn_candidate(s)
        if not re.match(r"^https?://", url):
            url = ""
            if not mpn:
                _add("symbol", lib, s["name"], "datasheet: no MPN", "no URL and no part number to look up", "ok", s["path"])
                continue
            if not (MOUSER_KEY or (DK_ID and DK_SECRET)):
                _add("symbol", lib, s["name"], "datasheet: needs lookup", f"MPN {mpn} - add a DigiKey or Mouser API key", "error", s["path"])
                continue
            if not apply:
                _add("symbol", lib, s["name"], "datasheet: look up", f"{mpn} on " + " / ".join(
                    n for n, ok in (("DigiKey", DK_ID and DK_SECRET), ("Mouser", MOUSER_KEY)) if ok), "plan", s["path"])
                continue
            hit, err = None, None
            for prov in (digikey, mouser):
                try:
                    hit = prov(mpn)
                except Exception as e:  # noqa: BLE001
                    err = str(e)[:150]
                if hit:
                    break
            if not hit:
                _add("symbol", lib, s["name"], "datasheet: not found", err or f"{mpn} not found at the distributors", "error", s["path"])
                continue
            url, src = hit["url"], hit["source"]
        elif not apply:
            _add("symbol", lib, s["name"], "datasheet: download", url, "plan", s["path"])
            continue
        fname = _safe_name(mpn or s["name"]) + ".pdf"
        try:
            dest = os.path.join(parts.DS_DIRS[0], fname)
            if not os.path.isfile(dest):
                dest = parts.save_upload(fname, _download_pdf(url))
            _link(db, s["path"], s["name"], dest, url, src)
            if src != "symbol field" and s.get("datasheet") in ("", "~", None):
                field_edits.append((s["name"], url))
            _add("symbol", lib, s["name"], "datasheet: stored", f"{fname} from {src}", "done", s["path"])
            parts.index_datasheets(db, dest)
        except Exception as e:  # noqa: BLE001
            _add("symbol", lib, s["name"], "datasheet: download failed", f"{url} - {str(e)[:150]}", "error", s["path"])


def _set_datasheet_fields(sym_file, edits):
    import partlib
    text = open(sym_file, encoding="utf-8", errors="replace").read()
    want = dict(edits)
    out, last = [], 0
    for name, a, b in partlib._symbol_spans(text):
        if name not in want:
            continue
        blk = text[a:b]
        url = want[name].replace("\\", "\\\\").replace('"', '\\"')
        blk2, n = re.subn(r'(\(property\s+"Datasheet"\s+)"(~?)"', lambda m: f'{m.group(1)}"{url}"', blk, count=1)
        if n:
            out.append(text[last:a] + blk2); last = b
    if not out:
        return 0
    _backup(sym_file, _root_of(sym_file))
    _write(sym_file, "".join(out) + text[last:])
    return len(out)


def _parse_syms(path):
    tree = parts._sexpr(open(path, encoding="utf-8", errors="replace").read())
    root = next((x for x in tree if isinstance(x, list) and x and x[0] == "kicad_symbol_lib"), tree)
    meta = {}
    for sym in root:
        if isinstance(sym, list) and len(sym) > 1 and sym[0] == "symbol":
            meta[sym[1]] = {"reference": parts._props(sym).get("Reference", ""),
                            "power": any(isinstance(x, list) and x and x[0] == "power" for x in sym)}
    return [{**s, **meta.get(s["name"], {})} for s in parts.parse_symbols(path)]


def _git_commit_all(msg):
    out = []
    for root in ENRICH_DIRS:
        if os.path.isdir(os.path.join(root, ".git")):
            subprocess.run(["git", "-C", root, "add", "-A"], capture_output=True)
            r = subprocess.run(["git", "-C", root, "-c", "user.name=ClusterHub library check", "-c", "user.email=parts@cnat.local",
                                "commit", "-q", "-m", msg], capture_output=True, text=True)
            if r.returncode == 0:
                p = subprocess.run(["git", "-C", root, "push", "-q"], capture_output=True, text=True, timeout=120)
                out.append(f"{root}: committed" + ("" if p.returncode == 0 else " (push failed)"))
    return out


# ------------------------------------------------------------------ job
def _run(db, now, apply, opts):
    try:
        fps, syms = [], []
        for root in ENRICH_DIRS:
            for dp, dn, fs in os.walk(root):
                dn[:] = [d for d in dn if d not in (".git", ".backups")]
                for f in fs:
                    p = os.path.join(dp, f)
                    lib = os.path.basename(dp)[:-7] if dp.endswith(".pretty") else f[:-10]
                    if opts.get("lib") and lib != opts["lib"]:
                        continue
                    if f.endswith(".kicad_mod") and dp.endswith(".pretty"):
                        fps.append(p)
                    elif f.endswith(".kicad_sym"):
                        syms.append(p)
        sym_lists = {}
        if opts.get("datasheets", True):
            for p in syms:
                try:
                    sym_lists[p] = _parse_syms(p)
                except Exception as e:  # noqa: BLE001
                    _add("symbol", os.path.basename(p), "", "datasheet: unreadable library", str(e)[:150], "error", p)
        with _lock:
            _job["total"] = (len(fps) if opts.get("models", True) else 0) + sum(len(v) for v in sym_lists.values())
        if opts.get("models", True) and fps:
            with _lock:
                _job["phase"] = "indexing KiCad's standard footprints"
            std = build_std_index()
            with _lock:
                _job["phase"] = f"3D models ({len(std['names'])} standard footprints with models to match against)"
            for p in sorted(fps):
                if _job["stop"]:
                    break
                try:
                    do_models(p, std, opts, apply)
                except Exception as e:  # noqa: BLE001
                    _add("footprint", os.path.basename(os.path.dirname(p))[:-7], os.path.basename(p)[:-10], "model: error", str(e)[:200], "error", p)
                with _lock:
                    _job["done"] += 1
        if opts.get("datasheets", True):
            with _lock:
                _job["phase"] = "datasheets"
            for p, lst in sym_lists.items():
                if _job["stop"]:
                    break
                edits = []
                do_datasheets(db, p, lst, apply, edits)
                if apply and edits:
                    n = _set_datasheet_fields(p, edits)
                    if n:
                        _add("symbol", os.path.basename(p)[:-10], "", "datasheet: fields written", f"{n} symbol Datasheet field(s) filled", "done", p)
        if apply:
            with _lock:
                _job["phase"] = "committing + re-indexing"
            for msg in _git_commit_all("Library check: 3D models + datasheets"):
                _add("library", "", "", "git", msg, "done")
            parts.reindex(db, now)
        with _lock:
            _job["phase"] = "stopped" if _job["stop"] else "finished"
    except Exception as e:  # noqa: BLE001
        with _lock:
            _job["error"] = f"{type(e).__name__}: {e}"[:400]
            _job["phase"] = "failed"
    finally:
        with _lock:
            _job["running"] = False
            _job["finished"] = int(time.time())


def start(db, now, apply=False, models=True, datasheets=True, generate=True, lib=""):
    with _lock:
        if _job["running"]:
            raise RuntimeError("a library check is already running")
        if not ENRICH_DIRS:
            raise RuntimeError("no library folders to check (set PARTS_LIB_DIRS / ENRICH_DIRS)")
        opts = {"models": models, "datasheets": datasheets, "generate": generate, "lib": lib}
        _job.update(running=True, stop=False, apply=apply, started=int(time.time()), finished=None, phase="scanning",
                    done=0, total=0, results=[], summary={}, error=None, options=opts)
    threading.Thread(target=_run, args=(db, now, apply, opts), daemon=True).start()
    return status(limit=0)


def stop():
    with _lock:
        _job["stop"] = True
    return status(limit=0)
