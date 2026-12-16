@echo off
rem SPDX-License-Identifier: AGPL-3.0-or-later
rem Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
rem Run the local model without MCP (e.g. in the background). See local_llm_mcp.py docstring.
uv run --quiet --script "%~dp0local_llm_mcp.py" generate %*
