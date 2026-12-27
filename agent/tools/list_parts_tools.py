"""Print the parts MCP server's tools: name, description, and input schema.

Run inside the venv:
    ~/kicad-agent/.venv/bin/python tools/list_parts_tools.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from kicad_agent.parts_mcp import list_parts_tools  # noqa: E402

for tool in list_parts_tools():
    fn = tool["function"]
    print(f"== {fn['name']}")
    print(f"   {fn['description']}")
    print(f"   inputs: {json.dumps(fn['parameters'].get('properties', {}))}")
    print(f"   required: {fn['parameters'].get('required', [])}")
