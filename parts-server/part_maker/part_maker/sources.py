"""Find a datasheet for a part number, downloading it into the datasheet index when needed.

Order: the index (file name, shorter prefixes, text search) > DigiKey > Mouser (enrich.py, when their API keys are
set) > LCSC's datasheet link from the parts search. Downloaded files are saved as <MPN>_datasheet.pdf through
partlib.fetch_datasheet, so the next lookup finds them by name.
"""
import os
import re

from . import clusterhub as ch, lcsc


def mpn_keys(mpn):
    """Strings that must appear in the right datasheet: the MPN's base, then shorter prefixes down to its core
    part number (SX1280IMLTRT -> ... SX1280; MAX17048G+T10 -> MAX17048G, MAX17048; TPS7A2033PDQNR -> ... TPS7A2033)."""
    base = re.split(r"[/#+,\s]", mpn.strip().upper())[0]
    keys = []
    for b in dict.fromkeys([base, base.split("-")[0]]):
        m = re.match(r"[A-Z]*\d+(?:[A-Z]\d+)*", b)
        core = min(len(b), max(4, len(m.group(0)) if m else 5))      # XT30 -> XT30 (4 is enough with a digit)
        for n in range(len(b), core - 1, -1):
            k = b[:n].rstrip("-")
            if re.search(r"\d", k) and len(k) >= core and k not in keys:
                keys.append(k)
    return keys


def datasheet_matches(pdf, mpn, pages=3):
    """True if the first pages of the PDF name the part (stops a wrong file being used)."""
    from . import package
    try:
        text = "".join(package.full_text(pdf, max_pages=pages)).upper()
    except Exception:  # noqa: BLE001
        return False
    flat = re.sub(r"[\s\-_]", "", text)
    return any(k in text or re.sub(r"[\-_]", "", k) in flat for k in mpn_keys(mpn))


def find_local(mpn, hint=""):
    from .server_tool import find_datasheet          # index lookup (name, prefixes, text search)
    p = find_datasheet(mpn, hint)
    if not hint and not datasheet_matches(p, mpn):
        raise FileNotFoundError(f"index lookup gave {os.path.basename(p)}, which is not about {mpn}")
    return p


def distributor_urls(mpn):
    """[(source, url)] best first. Network errors are collected, never fatal."""
    out, errs = [], []
    try:
        import enrich                                 # ClusterHub's DigiKey / Mouser clients
        if not (enrich.DK_ID and enrich.DK_SECRET):
            errs.append("DigiKey: DIGIKEY_CLIENT_ID/SECRET not both set")
        if not enrich.MOUSER_KEY:
            errs.append("Mouser: MOUSER_API_KEY not set")
        for fn in (enrich.digikey, enrich.mouser):
            try:
                r = fn(mpn)
                if r and r.get("url"):
                    out.append((r.get("source", fn.__name__), r["url"]))
            except Exception as e:  # noqa: BLE001
                errs.append(f"{fn.__name__}: {e}"[:160])
    except Exception as e:  # noqa: BLE001
        errs.append(f"enrich not available: {e}"[:120])
    try:
        for c in lcsc.part_search(mpn)[:3]:
            if c.get("datasheet"):
                out.append((f"LCSC {c['lcsc']}", c["datasheet"]))
    except Exception as e:  # noqa: BLE001
        errs.append(f"LCSC search: {e}"[:160])
    return out, errs


UA = "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
_HOP = [re.compile(r"""(?:window\.)?(?:top\.)?location(?:\.href)?\s*=\s*['"]([^'"]+)['"]""", re.I),
        re.compile(r"""<meta[^>]+http-equiv=["']?refresh["']?[^>]+url=([^"'>\s]+)""", re.I),
        re.compile(r"""<(?:iframe|embed|object)[^>]+(?:src|data)=["']([^"']+\.pdf[^"']*)["']""", re.I)]


def fetch_pdf(url, max_hops=4):
    """GET a datasheet, following HTTP redirects and the script/meta/iframe hops some sites use
    (LCSC: wmsc.lcsc.com page -> window.top.location -> datasheet.lcsc.com/...pdf). -> (bytes, final url)."""
    import urllib.parse
    import urllib.request
    ref = "https://www.lcsc.com/"
    for _ in range(max_hops + 1):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/pdf,text/html,*/*",
                                                   "Referer": ref})
        with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 - http(s) only, checked by caller
            data = r.read(60 * 1024 * 1024 + 1)
            final = r.geturl()
        if len(data) > 60 * 1024 * 1024:
            raise ValueError("larger than 60 MB")
        k = data.find(b"%PDF-", 0, 1024)
        if k >= 0:
            return data[k:], final
        page = data[:200000].decode("utf-8", "replace")
        nxt = next((m.group(1) for rx in _HOP for m in [rx.search(page)] if m), None)
        if not nxt:
            raise ValueError(f"{final} returned a web page, not a PDF")
        ref, url = final, urllib.parse.urljoin(final, nxt.replace("&amp;", "&"))
        if not re.match(r"^https?://", url):
            raise ValueError(f"odd redirect {url[:80]}")
    raise ValueError("too many redirects")


def _save_pdf(name, data):
    try:
        import parts                                   # same store as partlib.fetch_datasheet
        return parts.save_upload(name, data)
    except Exception:  # noqa: BLE001
        pl = ch._partlib()
        d = (getattr(pl, "parts", None) and pl.parts.DS_DIRS[0]) or None
        if not d:
            raise
        import os
        p = os.path.join(d, name)
        open(p, "wb").write(data)
        return p


def get_datasheet(mpn, hint=""):
    """-> (path, how). Raises FileNotFoundError with every reason when nothing works."""
    try:
        return find_local(mpn, hint), "datasheet index"
    except (FileNotFoundError, ValueError):
        pass
    if hint:
        raise FileNotFoundError(f"datasheet {hint} not in the index")
    urls, errs = distributor_urls(mpn)
    pl = ch._partlib()
    name = re.sub(r"[^A-Za-z0-9_.+\-]", "_", mpn) + "_datasheet.pdf"
    for src, url in urls:
        try:
            data, final = fetch_pdf(url)
            path = _save_pdf(name, data)
            if not datasheet_matches(path, mpn):
                os.remove(path)
                raise ValueError(f"the PDF from {final[:80]} does not name {mpn} on its first pages")
            return path, f"downloaded from {src}: {final}"
        except Exception as e:  # noqa: BLE001
            errs.append(f"{src} {url}: {e}"[:300])
            try:                                       # the server's own fetcher as a last try
                return pl.fetch_datasheet(url, name), f"downloaded from {src}: {url}"
            except Exception:  # noqa: BLE001
                pass
    raise FileNotFoundError(f"no datasheet for {mpn}: not in the index"
                            + (f"; tried {len(urls)} download link(s)" if urls else "; no distributor link")
                            + (f" ({'; '.join(errs[:4])})" if errs else ""))
