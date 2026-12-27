"""Loads this machine's addresses from ~/.config/kicad-agent/machines.env before the other modules read them.
Variables that are already set win."""
import os
from pathlib import Path

try:
    for _line in (Path.home() / ".config/kicad-agent/machines.env").read_text(encoding="utf-8").splitlines():
        _k, _eq, _v = _line.partition("=")
        if _eq and not _k.lstrip().startswith("#"):
            os.environ.setdefault(_k.strip(), _v.strip().strip("\"'"))
except OSError:
    pass
