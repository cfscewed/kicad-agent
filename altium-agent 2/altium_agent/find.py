"""Which project is meant: from the .md of the board, or from the words of the request."""
import re
from pathlib import Path

NAMED = re.compile(r"(?im)^[\s>#*|_-]*(?:design|project|board|repo(?:sitory)?)[ _-]*name[*_`\s]*[:|=][\s*`|\"']*([A-Za-z0-9][\w.-]*[\w])")
TITLE = re.compile(r"(?m)^#\s+(.+)$")
MORE = re.compile(r"[-_](?:v?\d+(?:[._]\d+)*[a-z]?)$", re.I)           # -v10, -2: another version of the same board


def slug(t):
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")


def from_md(name, text):
    """Names the .md gives, the surest first."""
    out = [m[1] for m in NAMED.finditer(text[:20000])][:3]
    stem = Path(name or "").stem
    if stem:
        out.append(stem)
        out.append(re.sub(r"(?i)[-_ ]*(?:pcb|board|design)?[-_ ]*(?:brief|spec(?:ification)?|plan)?(?:[-_ ]*v?\d+(?:\.\d+)*)?(?: ?\(\d+\))?$", "", stem))
    m = TITLE.search(text[:5000])
    if m:
        out.append(re.split(r"[:(]| - ", m[1])[0])
    return [x for x in dict.fromkeys(slug(x) for x in out) if len(x) > 2]


def in_words(words, names):
    """Projects named in the request itself, the longest name first."""
    low = " " + re.sub(r"[^a-z0-9._-]+", " ", words.lower()) + " "
    out = [n for n in names if re.search(rf"(?<![\w-]){re.escape(n.lower())}(?![\w-])", low.replace(". ", " "))]
    if not out:                                                   # "convert the water sensor node v4 to altium"
        flat = " " + slug(words).replace("-", " ") + " "
        out = [n for n in names if len(slug(n).split("-")) > 1 and f" {slug(n).replace('-', ' ')} " in flat]
    return sorted(out, key=len, reverse=True)


def family(name, names):
    """The project and its other versions: elrs-tx, elrs-tx-2, elrs-tx-v10."""
    base = slug(name)
    return [n for n in names if slug(n) == base or MORE.sub("", slug(n)) == base]


def near(name, names, how_many=5):
    """Projects that share the most words with a name."""
    want = set(slug(name).split("-")) - {"board", "pcb", "the"}
    score = {n: len(want & set(slug(n).split("-"))) for n in names}
    return [n for n in sorted(names, key=lambda n: -score[n]) if score[n] > 1 or (score[n] and len(want) < 3)][:how_many]


def choose(words, files, earlier, names, built=lambda n: ""):
    """-> (project, others like it, where the name came from) or (None, near names, the name that was looked for)."""
    hit = in_words(words, names)
    if hit:
        return hit[0], [], "your message"
    asked = ""
    for where, sets in (("the .md", [from_md(f.get("name", ""), f.get("text", "")) for f in files]), ("the board earlier in this chat", earlier)):
        for cand in sets:
            for c in cand:
                fam = family(c, names) or (family(MORE.sub("", c), names) if MORE.search(c) else [])
                exact = [n for n in fam if slug(n) == c]
                if MORE.search(c) and exact:
                    return exact[0], [n for n in fam if n != exact[0]], where
                if fam:
                    fam.sort(key=lambda n: (built(n), slug(n) == c), reverse=True)
                    return fam[0], fam[1:], where
            asked = asked or (cand[0] if cand else "")
    return None, near(asked or words, names), asked
