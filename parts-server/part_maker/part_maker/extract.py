"""Pull the pin table out of a datasheet PDF with pdfplumber.

1. find_pin_pages   score pages by pin-table headings
2. tables_on_pages  ruled tables first, text-aligned tables as fallback; continuation pages merged
3. map_columns      header keywords + cell content decide which column is number/name/type/description.
                    An optional LLM mapper is asked ONLY for the column indices, and its answer is
                    re-checked against the cell contents before it is used.
4. rows_to_pins     one Pin per pin number (cells like '5, 13, 20' become three pins)
"""
import json
import re

import pdfplumber

from .pintable import Pin, clean_cell, clean_name, split_numbers, type_from_code, classify

HEAD_RE = re.compile(r"pin\s*(description|definition|function|assignment|configuration|out|list)s?|"
                     r"pinout|terminal\s*(function|description|configuration)s?|ball\s*(map|description)|"
                     r"signal\s*description", re.I)
TABLE_CAP_RE = re.compile(r"Table\s+\d+\.?\s*[^\n]{0,80}?\bpin(?:/ball|out)?\s*(?:definition|description|assignment|"
                          r"function|configuration)s?", re.I)
NUM_HDR = re.compile(r"^(pin\s*(no\.?|num(ber)?|#)?|no\.?|#|num(ber)?|terminal\s*(no\.?)?|ball(\s*no\.?)?|"
                     r"(qfn|dfn|son|soic|tssop|bga|wlcsp|lga|sot|msop|vqfn|wqfn|uqfn|lqfp|tqfp)[\w\s\-]*)$", re.I)
NAME_HDR = re.compile(r"^(pin\s*name|name|signal(\s*name)?|symbol|mnemonic|terminal(\s*name)?|pin\s*label|label)"
                      r"(\s*\(.*)?$", re.I)
TYPE_HDR = re.compile(r"^(type|i/o|io|dir(ection)?|pin\s*type|i/o\s*type|type\s*\(.*\)|.*\btype\b.*|i/o\s*\(.*\))$", re.I)
DESC_HDR = re.compile(r"^(desc(ription)?|function(al)?(\s*description)?|pin\s*function|comments?|"
                      r"alternate\s*functions?|additional\s*functions?)$", re.I)
NUM_CELL = re.compile(r"^\s*((\d{1,4}|[A-Z]{1,2}\d{1,2}|EP|EPAD)(\s*[,;\-]\s*(\d{1,4}|[A-Z]{1,2}\d{1,2}))*|0\s*\(?EP\)?)\s*$", re.I)
NAME_CELL = re.compile(r"^~?\{?[A-Za-z][A-Za-z0-9_/\-\.\+\{\}~\[\]]{0,23}$")


# ------------------------------------------------------------------ pages
def page_texts(pdf_path, pages=None):
    with pdfplumber.open(pdf_path) as pdf:
        idx = range(len(pdf.pages)) if pages is None else [p - 1 for p in pages if 0 < p <= len(pdf.pages)]
        return {i + 1: (pdf.pages[i].extract_text() or "") for i in idx}


def find_pin_pages(pdf_path, max_pages=60):
    """Pages most likely to hold the pin description table, best first: [(page, score)]."""
    out = []
    with pdfplumber.open(pdf_path) as pdf:
        for i, page in enumerate(pdf.pages[:max_pages]):
            t = page.extract_text() or ""
            score = 4 * len(HEAD_RE.findall(t))
            if TABLE_CAP_RE.search(t):
                score += 25                        # "Table 12. ... pin/ball definition"
            elif re.search(r"Figure\s+\d+\.?\s*[^\n]{0,50}pinout", t, re.I):
                score -= 8 * len(re.findall(r"Figure\s+\d+\.?\s*[^\n]{0,50}pinout", t, re.I))
            score += 2 * len(re.findall(r"\bpin\s*(name|no\.?|number)\b", t, re.I))
            score += min(10, len(re.findall(r"(?m)^\s*\d{1,3}\s+[A-Z][A-Z0-9_/]{1,15}\s", t)) // 2)
            if re.search(r"register|bit\s*field|ordering information|revision history", t[:400], re.I):
                score -= 4
            if score > 3:
                out.append((i + 1, score))
    out.sort(key=lambda x: -x[1])
    return out


# ------------------------------------------------------------------ tables
def _tables(page):
    found = []
    for settings in (None, {"vertical_strategy": "text", "horizontal_strategy": "text", "snap_tolerance": 3,
                            "join_tolerance": 3, "intersection_tolerance": 5}):
        try:
            tbls = page.extract_tables() if settings is None else page.extract_tables(settings)
        except Exception:
            tbls = []
        tbls = [[[c if c is not None else "" for c in row] for row in t] for t in tbls if t and len(t) >= 2]
        tbls = [t for t in tbls if max(len(r) for r in t) >= 2]
        found += [(t, "ruled" if settings is None else "text") for t in tbls]
    return found


def tables_on_pages(pdf_path, pages):
    """[{page, kind, rows}] for every table on the given pages (1-based)."""
    out = []
    with pdfplumber.open(pdf_path) as pdf:
        for p in pages:
            if 0 < p <= len(pdf.pages):
                found = _tables(pdf.pages[p - 1])
                if any(k == "ruled" and _header_index(r) >= 0 for r, k in found):
                    found = [(r, k) for r, k in found if k == "ruled"]   # text strategy only if ruled failed
                for rows, kind in found:
                    width = max(len(r) for r in rows)
                    rows = [list(r) + [""] * (width - len(r)) for r in rows]
                    out.append({"page": p, "kind": kind, "rows": rows})
    return out


PKG_HDR = re.compile(r"^(?:TSSOP|SSOP|SOIC|SO|MSOP|LQFP|TQFP|QFP|UFQFPN|VFQFPN|QFN|VQFN|WQFN|DFN|SON|WLCSP|"
                     r"UFBGA|TFBGA|LFBGA|BGA|LGA|SOT|CSP)[\-\s]?\d{1,3}\b", re.I)


def _hdr_like(c):
    return bool(NUM_HDR.match(c) or NAME_HDR.match(c) or TYPE_HDR.match(c) or DESC_HDR.match(c) or PKG_HDR.match(c))


def unrotate(cell):
    """Header text printed sideways comes out reversed ('46PFQL' -> 'LQFP64', 'epyt\\nniP' -> 'Pin type')."""
    c = clean_cell(cell).replace("\n", " ")
    if not c or _hdr_like(c):
        return c
    r = clean_cell((cell or "")[::-1]).replace("\n", " ")
    return r if _hdr_like(r) else c


def _header_index(rows):
    """Index of the header row (first row with >=2 header-like cells), or -1."""
    for i, r in enumerate(rows[:10]):
        cells = [unrotate(c) for c in r]
        hits = sum(_hdr_like(c) for c in cells if c)
        if hits >= 2:
            return i
    return -1


# ------------------------------------------------------------------ column mapping
def _col_stats(rows, col):
    vals = [clean_cell(r[col]).replace("\n", " ") for r in rows if col < len(r)]
    vals = [v for v in vals if v and v not in ("-", "\u2013", "\u2014")]   # '-' = not in this package
    n = max(1, len(vals))
    return {
        "filled": len(vals) / max(1, len(rows)),
        "num": sum(bool(NUM_CELL.match(v)) for v in vals) / n,
        "name": sum(bool(NAME_CELL.match(clean_name(v))) for v in vals) / n,
        "type": sum(type_from_code(v) is not None or v in ("-", "--") for v in vals) / n,
        "len": sum(len(v) for v in vals) / n,
    }


def heuristic_mapping(header, body, package=""):
    """{'number','name','type','description'} column indices (type/description may be None) + confidence."""
    ncol = max(len(r) for r in [header] + body) if body else len(header)
    hdr = [unrotate(c) for c in header] + [""] * ncol
    stats = [_col_stats(body, c) for c in range(ncol)]
    m, why = {"number": None, "name": None, "type": None, "description": None}, []

    num_cols = [c for c in range(ncol) if hdr[c] and (NUM_HDR.match(hdr[c]) or PKG_HDR.match(hdr[c]))
                and stats[c]["num"] >= 0.7]
    if len(num_cols) > 1:                  # one pin-number column per package: use the part's package only
        norm = lambda x: re.sub(r"[^A-Z0-9]", "", x.upper())  # noqa: E731
        pk = norm(package)
        best = [c for c in num_cols if pk and norm(hdr[c]) == pk]
        if not best and pk:
            fam_pins = re.match(r"([A-Z]+?)(\d+)$", pk)
            if fam_pins:
                best = [c for c in num_cols if norm(hdr[c]).endswith(fam_pins.group(2))
                        and fam_pins.group(1) in norm(hdr[c])]
        if len(best) == 1:
            why.append(f"package column {hdr[best[0]]!r} (for {package})")
            num_cols = best
        else:
            why.append(f"one pin-number column per package {[hdr[c] for c in num_cols]} - "
                       f"package {'not known' if not package else repr(package) + ' not among them'}")
            return m, "low", why
    if num_cols:
        m["number"] = num_cols[0]
    for key, rx in (("name", NAME_HDR), ("type", TYPE_HDR), ("description", DESC_HDR)):
        for c in range(ncol):
            if c not in m.values() and hdr[c] and rx.match(hdr[c]):
                m[key] = c
                break
    # content fallbacks
    if m["number"] is None:
        cand = [c for c in range(ncol) if stats[c]["num"] >= 0.8 and stats[c]["filled"] >= 0.6]
        if cand:
            m["number"] = cand[0]
            why.append("number column found by content")
    if m["name"] is None:
        cand = [c for c in range(ncol) if c not in m.values() and stats[c]["name"] >= 0.8 and stats[c]["len"] <= 14]
        if cand:
            m["name"] = cand[0]
            why.append("name column found by content")
    if m["type"] is None:
        cand = [c for c in range(ncol) if c not in m.values() and stats[c]["type"] >= 0.7]
        if cand:
            m["type"] = cand[0]
    if m["description"] is None:
        cand = sorted((c for c in range(ncol) if c not in m.values() and stats[c]["len"] > 12), key=lambda c: -stats[c]["len"])
        if cand:
            m["description"] = cand[0]
    ok = mapping_valid(m, body)
    conf = "high" if ok and len(num_cols) <= 1 and not any("content" in w for w in why) else ("medium" if ok else "low")
    return m, conf, why + ([] if ok else ["mapping failed content checks"])


def mapping_valid(m, body):
    """A mapping is only used if the cells agree with it (applies to LLM answers too)."""
    if m.get("number") is None or m.get("name") is None or m["number"] == m["name"]:
        return False
    ncol = max(len(r) for r in body) if body else 0
    for k in ("number", "name", "type", "description"):
        if m.get(k) is not None and not (isinstance(m[k], int) and 0 <= m[k] < ncol):
            return False
    s_num, s_name = _col_stats(body, m["number"]), _col_stats(body, m["name"])
    if s_num["num"] < 0.8 or s_name["name"] < 0.7:
        return False
    if m.get("type") is not None and _col_stats(body, m["type"])["type"] < 0.5:
        return False
    return True


def llm_mapping(header, body, ask):
    """Ask the LLM for column indices only. `ask(prompt) -> str`. Returns mapping or None."""
    sample = [header] + body[:6]
    prompt = ("Below are the first rows of a pin table from an IC datasheet, as JSON (a list of rows, each a list of "
              "cells). Reply with JSON only: {\"number\": i, \"name\": i, \"type\": i or null, \"description\": i or null} "
              "giving the 0-based column index of the pin number, pin name, pin type (I/O/P...) and description. "
              "Do not output pins.\n\n" + json.dumps(sample)[:6000])
    try:
        txt = ask(prompt)
        js = json.loads(re.search(r"\{.*\}", txt, re.S).group(0))
        m = {k: (int(js[k]) if js.get(k) is not None else None) for k in ("number", "name", "type", "description")}
    except Exception:
        return None
    return m if mapping_valid(m, body) else None


# ------------------------------------------------------------------ text-line parser
# For tables pdfplumber can't split into cells (rows ruled but no column lines, or no rules at all), parse the
# page text line by line: "<number(s)> <NAME> <TYPE> <description>". A type token is required, so prose,
# register tables and pinout-figure labels don't match.
_TYPE_TOK = r"(?:I/O|I/O/Z|IO|OD|O/OD|AI|AO|AIO|DI|DO|PWR|GND|NC|PI|PO|[IOPAGSB]|-|\u2013|\u2014)"
_NUM_TOK = r"(?:\d{1,3}|[A-Z]{1,2}\d{1,2})"
LINE_RE = re.compile(rf"^\s*(?P<num>{_NUM_TOK}(?:\s*,\s*{_NUM_TOK})*)\s+"
                     rf"(?P<name>~?\{{?[A-Za-z][A-Za-z0-9_/\-\.\{{\}}~\[\]#]{{0,31}})\s+"
                     rf"(?P<type>{_TYPE_TOK})(?=\s|$)\s*(?P<desc>.*)$")
LINE_HDR = re.compile(r"\bpin\b.*\bname\b|\bname\b.*\btype\b", re.I | re.S)


def parse_text_lines(text, page):
    """Pins from one page of text. Returns (pins, info)."""
    pins, lines = [], []
    for ln in text.splitlines():
        m = LINE_RE.match(ln)
        if m:
            lines.append(m)
    for m in lines:
        nums, note = split_numbers(m.group("num"))
        if not nums:
            continue
        typ = m.group("type").replace("\u2013", "-").replace("\u2014", "-")
        for n in nums:
            p = Pin(number=n, name=clean_name(m.group("name")), ds_type=typ, description=m.group("desc").strip(),
                    page=page, ds_number=n)
            if note:
                p.notes.append(note)
            pins.append(p)
    return pins, {"header": bool(LINE_HDR.search(text)), "lines": len(lines)}


def _contiguous(pins):
    nums = sorted({int(p.number) for p in pins if p.number.isdigit()})
    return bool(nums) and len(nums) == len({p.number for p in pins}) and nums == list(range(nums[0], nums[-1] + 1))


def lines_from_pages(texts):
    """Run the line parser over pages; keep pages with >= 3 rows (a table, not a stray line)."""
    pins, used, header = [], [], False
    for pg, txt in sorted(texts.items()):
        ps, info = parse_text_lines(txt, pg)
        if len(ps) >= 3:
            pins += ps
            used.append(pg)
            header |= info["header"]
    conf = "high" if pins and header and _contiguous(pins) else ("medium" if len(pins) >= 3 else "low")
    return pins, used, conf


# ------------------------------------------------------------------ rows -> pins
def rows_to_pins(body, m, page):
    pins, problems = [], []
    last = None
    for r in body:
        num_cell = r[m["number"]] if m["number"] < len(r) else ""
        name_cell = r[m["name"]] if m["name"] < len(r) else ""
        if not clean_cell(num_cell) and not clean_cell(name_cell):
            continue
        if not clean_cell(num_cell) and last is not None:        # wrapped description row
            if m.get("description") is not None:
                last.description = (last.description + " " + clean_cell(r[m["description"]])).strip()
            continue
        if clean_cell(num_cell) in ("-", "\u2013", "\u2014", "NC*"):
            continue                                   # not bonded out in this package
        nums, note = split_numbers(num_cell)
        name = clean_name(name_cell)
        if not nums:
            if note:
                problems.append(f"page {page}: {note}")
            continue
        if not name or not re.fullmatch(r"~?\{?[A-Za-z0-9][A-Za-z0-9_/\-\.\+\{\}~\[\]#]{0,31}", name):
            problems.append(f"page {page}: pin {','.join(nums)} has unreadable name {clean_cell(name_cell)!r}")
            continue
        ds_type = clean_cell(r[m["type"]]) if m.get("type") is not None else ""
        desc = re.sub(r"\s+", " ", clean_cell(r[m["description"]])) if m.get("description") is not None else ""
        for n in nums:
            p = Pin(number=n, name=name, ds_type=ds_type, description=desc, page=page, ds_number=n)
            if note:
                p.notes.append(note)
            pins.append(p)
            last = p
    return pins, problems


def extract_pins(pdf_path, pages=None, package="", ask_llm=None):
    """Main entry. Returns dict(pins=[Pin], pages=[...], mapping, confidence, problems, page_text={page: text})."""
    cand = find_pin_pages(pdf_path)
    if pages is None:
        if not cand:
            return {"pins": [], "pages": [], "mapping": None, "confidence": "low",
                    "problems": ["no pin description page found"], "page_text": {}}
        top = cand[0][0]
        pages = sorted({top} | {p for p, s in cand if abs(p - top) <= 2 and s >= cand[0][1] / 3})
        pages = list(range(pages[0], pages[-1] + 2))       # include a possible continuation page
        texts = page_texts(pdf_path, list(range(top + 1, top + 16)))
        nxt = top + 1                                      # long tables: follow pages that repeat the header
        while texts.get(nxt) and re.search(r"pin\s*name|pin\s*number|pin\s*no", texts[nxt], re.I) \
                and not re.search(r"^\s*\d+(\.\d+)*\s+(Electrical|Package|Memory)", texts[nxt][:300], re.I | re.M):
            pages.append(nxt)
            nxt += 1
        pages = sorted(set(pages))
    tables = tables_on_pages(pdf_path, pages)
    result = {"pins": [], "pages": pages, "mapping": None, "confidence": "low", "problems": [], "candidates": cand[:5]}
    header, mapping, conf, ncol = None, None, "low", 0
    used_pages = []
    for t in tables:
        rows = t["rows"]
        hi = _header_index(rows)
        if hi >= 0:
            hdr, body = rows[hi], rows[hi + 1:]
            mp, cf, why = heuristic_mapping(hdr, body, package)
            if cf == "low" and ask_llm:
                lm = llm_mapping(hdr, body, ask_llm)
                if lm:
                    mp, cf, why = lm, "medium", why + ["columns mapped by LLM (checked against cells)"]
            if cf == "low":
                result["problems"] += [f"page {t['page']}: table skipped ({'; '.join(why)})"]
                continue
            header, mapping, conf, ncol = hdr, mp, cf, len(hdr)
            result["problems"] += [f"page {t['page']}: {w}" for w in why]
        elif mapping is not None and len(rows[0]) == ncol and mapping_valid(mapping, rows):
            body = rows                                         # continuation table, same columns, no header
        else:
            continue
        pins, probs = rows_to_pins(body, mapping, t["page"])
        if pins:
            used_pages.append(t["page"])
        result["pins"] += pins
        result["problems"] += probs
    texts = page_texts(pdf_path, pages)
    lpins, lused, lconf = lines_from_pages(texts)
    rank = {"high": 2, "medium": 1, "low": 0}
    use_lines = bool(lpins) and (not result["pins"] or len(lpins) > len(result["pins"]) or
                                 rank[lconf] > rank[conf])
    if use_lines:
        if result["pins"]:
            result["problems"].append(f"table cells gave {len(result['pins'])} pins, text lines gave {len(lpins)}: "
                                      "using text lines")
        result["pins"], used_pages, conf, mapping = lpins, lused, lconf, {"method": "text lines"}
        header = None
    elif result["pins"] and lpins:
        a = sorted((p.number, p.name) for p in result["pins"])
        b = sorted((p.number, p.name) for p in lpins)
        if not set(b) <= set(a):          # lines contradicting the table (not just missing wrapped rows)
            result["problems"].append("table cells and text lines disagree: " + str(sorted(set(a) ^ set(b))[:6]))
            conf = "medium"
    if not result["pins"]:
        result["problems"].append("no pin rows extracted")
    if any("package column" in x for x in result["problems"]):
        result["pins"] = _merge_bonded(result["pins"], result["problems"])
    for p in result["pins"]:
        classify(p)
    result.update(mapping=mapping, confidence=conf if result["pins"] else "low", header=header,
                  pages=sorted(set(used_pages)) or pages)
    # checks need the pin pages plus the next page (pinout figure) for cross-checks
    want = sorted(set(result["pages"]) | {max(result["pages"]) + 1})
    result["page_text"] = {k: v for k, v in page_texts(pdf_path, want).items()}
    return result


def _merge_bonded(pins, problems):
    """Multi-package tables: in small packages several pads share one pin (ST: TSSOP20 pin 7 = PA1, PA2, PA3).
    Same number, different names -> one pin 'PA1/PA2/PA3', as the datasheet's pinout drawing names it."""
    by, order = {}, []
    for p in pins:
        if p.number not in by:
            by[p.number] = []
            order.append(p.number)
        by[p.number].append(p)
    out = []
    for n in order:
        g = by[n]
        names = list(dict.fromkeys(x.name for x in g))
        p = g[0]
        if len(names) > 1:
            p.name = "/".join(names)
            types = {x.ds_type for x in g}
            p.ds_type = g[0].ds_type if len(types) == 1 else "I/O"
            p.notes.append(f"pads bonded together on this pin: {', '.join(names)}")
            problems.append(f"pin {n}: {p.name} share one pin in this package")
        out.append(p)
    return out
