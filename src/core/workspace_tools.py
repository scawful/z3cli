"""Shared schemas for the workspace tools (read, search, shell).

The workspace bridge serves these tools and tool adapters re-export them, so
the parameter schema lives here once.
"""

from __future__ import annotations

WORKSPACE_SEARCH_PARAMETERS: dict = {
    "type": "object",
    "properties": {
        "pattern": {
            "type": "string",
            "description": "Text to find. Plain text unless regex is true; in plain text, A|B|C matches any of the pieces.",
        },
        "path_glob": {
            "type": "string",
            "description": "Optional pathspec to limit the search, e.g. 'Menu/' or '*.json'.",
        },
        "regex": {
            "type": "boolean",
            "description": "Treat pattern as an extended regular expression (default false).",
            "default": False,
        },
        "ignore_case": {
            "type": "boolean",
            "description": "Case-insensitive match (default true).",
            "default": True,
        },
        "max_results": {
            "type": "integer",
            "description": "Maximum matching lines to return (default 80, max 300).",
            "default": 80,
        },
    },
    "required": ["pattern"],
}
