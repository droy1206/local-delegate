# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""End-to-end test over MCP stdio, launched exactly as Claude Code launches it (from ~/.claude.json).
Usage: python test_mcp_client.py status|fixtures|fallback"""
import asyncio
import json
import subprocess
import sys
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

here = Path(__file__).resolve().parent
cfg = json.loads((Path.home() / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]["local-llm"]
params = StdioServerParameters(command=cfg["command"], args=cfg["args"], env={**(cfg.get("env") or {}), "LOCAL_LLM_BENCH": "1"})

FUNC = '''from decimal import Decimal, InvalidOperation

def parse_amount(s: str) -> Decimal:
    """Parse a money string like "$1,234.50", "(12.00)" (negative), "-3", " 7.1 " into Decimal (2 dp).
    Raises ValueError for empty or non-numeric input."""
    t = s.strip()
    if not t:
        raise ValueError("empty")
    neg = t.startswith("(") and t.endswith(")")
    if neg:
        t = t[1:-1]
    t = t.replace("$", "").replace(",", "").strip()
    try:
        d = Decimal(t)
    except InvalidOperation:
        raise ValueError(f"not a number: {s!r}") from None
    if neg:
        d = -d
    return d.quantize(Decimal("0.01"))
'''


def text(res) -> str:
    return "\n".join(c.text for c in res.content if getattr(c, "type", "") == "text")


async def main(mode: str) -> None:
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = await s.list_tools()
            print("tools:", [t.name for t in tools.tools])
            if mode in ("status", "fallback"):
                res = await s.call_tool("local_status", {})
                print(f"local_status is_error={res.is_error}\n{text(res)}")
            if mode == "fallback":
                for name, args in [("local_generate", {"prompt": "say hi"}),
                                   ("local_extract", {"path": str(here / "small.log"), "instructions": "errors"})]:
                    res = await s.call_tool(name, args)
                    print(f"\n{name} is_error={res.is_error}\n{text(res)}")
            if mode == "fixtures":
                prompt = ("Write a pytest test module for this function. Use @pytest.mark.parametrize with at least "
                          "12 valid cases (cover $, commas, parentheses negatives, leading minus, whitespace, rounding "
                          "to 2 dp) and a separate parametrized test for at least 4 inputs that must raise ValueError. "
                          "Import it with `from amount import parse_amount`. Output only the Python code, no fences.\n\n"
                          + FUNC)
                res = await s.call_tool("local_generate", {"prompt": prompt, "max_tokens": 3000}, read_timeout_seconds=900)
                code = text(res)
                print(f"local_generate is_error={res.is_error}, {len(code)} chars")
                code = code.strip().removeprefix("```python").removeprefix("```").removesuffix("```").strip()
                fx = here / "fixtures_demo"
                fx.mkdir(exist_ok=True)
                (fx / "amount.py").write_text(FUNC, encoding="utf-8")
                (fx / "test_amount.py").write_text(code + "\n", encoding="utf-8")
                print(code)
                p = subprocess.run([sys.executable, "-m", "pytest", "-q", str(fx)], capture_output=True, text=True, cwd=fx)
                print("--- pytest:\n" + p.stdout[-2500:] + p.stderr[-800:])


asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "status"))
