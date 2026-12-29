"""Live progress for the dashboard (plan-fix v1.9).

The 8080 dashboard shows a line of the agent's log as a step only when it reads "[round] <name> -> <text>". The model's
tool calls are logged that way, but every other decision is logged as "[plan] ...", "[module] ...", "[layout] ..." and was
not shown. A board that is built from the connections in its brief makes no tool calls, so its whole run looked empty.

show_all() is called by run.py. It turns every "[name] text" line into a step, whichever file logs it, so a new log line
never has to be added to a list. Nothing in here may stop a design: on any error the line is passed on as it is.
"""
import re
import sys
import time

TAG = re.compile(r"\[([a-z][\w-]*)\]\s+(\S.*)")
AS_IS = {"round", "warn"}       # the dashboard shows these itself
HIDDEN = {"llm"}                # token counts, for the log only
WIDTH = 185                     # the dashboard cuts a step at 200 characters


def pieces(text, width=WIDTH):
    """The text in parts of at most width characters, cut between words."""
    out = []
    while len(text) > width:
        cut = text.rfind(" ", width // 2, width)
        cut = cut if cut > 0 else width
        out.append(text[:cut].rstrip())
        text = "... " + text[cut:].lstrip()
    return out + [text]


def as_steps(line):
    """One line of the log as the lines the dashboard shows."""
    m = TAG.match(line)
    if not m or m.group(1) in AS_IS | HIDDEN:
        return [line]
    return [f"[round] {m.group(1)} -> {p}" for p in pieces(m.group(2).strip())]


class _Steps:
    """Stands in for sys.stderr and rewrites complete lines."""

    def __init__(self, stream):
        self._stream, self._part = stream, ""

    def write(self, text):
        self._part += text
        *lines, self._part = self._part.split("\n")
        for line in lines:
            try:
                new = as_steps(line)
            except Exception:
                new = [line]
            self._stream.write("".join(x + "\n" for x in new))
        return len(text)

    def flush(self):
        if self._part and not self._part.startswith("["):       # half a line, for example a traceback without its end
            self._stream.write(self._part)
            self._part = ""
        self._stream.flush()

    def __getattr__(self, name):
        return getattr(self._stream, name)


def show_all():
    """For run.py. In a terminal the log stays as it is."""
    if not isinstance(sys.stderr, _Steps) and not sys.stderr.isatty():
        sys.stderr = _Steps(sys.stderr)


def say(name, text):
    print(f"[{name}] {text}", file=sys.stderr, flush=True)


PASS = re.compile(r"Auto-routing pass #(\d+).*?completed in ([\d.]+) (\w+).*?\((\d+) unrouted(?: and (\d+) violations)?\)")


class PiLog:
    """Reads what the build on the Pi prints and says the parts of it that matter. quiet: a trial placement."""

    def __init__(self, quiet=False, now=time.monotonic):
        self.quiet, self.now, self.best, self.seen = quiet, now, None, ""
        self.start = self.last = now()

    def line(self, line):
        if line.startswith("step: "):
            if not self.quiet:
                self.last = self.now()
                if line.startswith("step: round "):         # plan-fix v1.11: the router starts from the beginning
                    self.best, self.seen = None, ""
                say("pcb", line[6:])
        elif line.startswith("placer "):
            if self.now() - self.last >= 30:                    # its own words are for tuning: only show that it is at work
                self.last = self.now()
                say("place", f"still arranging the parts, {self.now() - self.start:.0f} s so far")
        else:
            m = PASS.search(line)
            tidy = re.search(r"Optimization stage started|Optimizer pass #(\d+):.*?incomplete connections: (\d+)", line)
            if m and m.group(1) != self.seen:                   # the last pass can come twice
                self.seen = m.group(1)
                self.last = self.now()
                n = int(m.group(4))
                note = "" if self.best is None else ", the best so far" if n < self.best else f" (best so far: {self.best})" if n > self.best else ""
                self.best = n if self.best is None else min(n, self.best)
                say("route", f"pass {m.group(1)}: {n} connections still open{note}"
                    + (f", {m.group(5)} spacing faults" if m.group(5) else "") + f", {float(m.group(2)):.0f} {m.group(3)}")
            elif tidy:
                self.last = self.now()
                say("route", f"shortening the tracks, round {tidy.group(1)}: {tidy.group(2)} connections still open" if tidy.group(1)
                    else "all passes done, now shortening the tracks")
            elif line.startswith("router: ") and self.now() - self.last >= 170:
                self.last = self.now()
                say("route", f"still routing, {line[8:]} so far")
            elif line.startswith("freerouting stopped"):
                say("route", line)
