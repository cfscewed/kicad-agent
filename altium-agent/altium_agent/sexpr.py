"""Reads KiCad's text files. A node is a list: [name, value or node, ...]; text that was in quotes is a Q."""
import re

TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([()])|([^\s()"]+)', re.S)
ESC = {"n": "\n", "r": "\r", "t": "\t"}


class Q(str):
    """Text that was written in quotes."""


def load(text):
    root = None
    stack = []
    for m in TOKEN.finditer(text):
        if m[2] == "(":
            node = []
            if stack:
                stack[-1].append(node)
            stack.append(node)
        elif m[2] == ")":
            if not stack:
                raise ValueError("a closing bracket too many: the file is damaged")
            root = stack.pop()
            if not stack:
                return root
        elif stack:
            stack[-1].append(Q(re.sub(r"\\(.)", lambda e: ESC.get(e[1], e[1]), m[1], flags=re.S)) if m[3] is None else m[3])
    raise ValueError("the file ends too early: it is damaged")


def all_(node, *names):
    return [c for c in node if isinstance(c, list) and c and c[0] in names]


def one(node, name):
    for c in node:
        if isinstance(c, list) and c and c[0] == name:
            return c
    return None


def val(node, name, default=None, i=1):
    c = one(node, name)
    return c[i] if c and len(c) > i and not isinstance(c[i], list) else default


def num(node, name, default=0.0, i=1):
    v = val(node, name, None, i)
    return default if v is None else float(v)


def nums(node, name):
    c = one(node, name)
    return [float(v) for v in c[1:] if not isinstance(v, list)] if c else None


def flag(node, name):
    """(hide yes), (hide) and a bare word hide all count."""
    c = one(node, name)
    return (len(c) < 2 or c[1] != "no") if c else any(x == name and not isinstance(x, (list, Q)) for x in node[1:])


def pts(node):
    c = one(node, "pts")
    return [(float(p[1]), float(p[2])) for p in all_(c or [], "xy")]
