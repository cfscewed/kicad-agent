"""part_maker: make KiCad parts from datasheet pin tables, with checks.

Core is independent of ClusterHub so the planner step and the MPN portal can share it.
The LLM (if used at all) only maps table columns; it never writes pins or symbols.
"""
VERSION = "1.9.1"
