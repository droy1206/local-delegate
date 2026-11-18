@echo off
rem Run the local model without MCP (e.g. in the background). See local_llm_mcp.py docstring.
uv run --quiet --script "%~dp0local_llm_mcp.py" generate %*
