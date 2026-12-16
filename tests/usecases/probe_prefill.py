# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""Prefill-speed probe: send a household-treasury haystack of N tokens with n_predict=1 (prompt cache off) and
print the server's prefill speed plus peak shared GPU memory (all adapters). Server must already be running.

  uv run --quiet --with httpx --with pillow --with pillow-heif --with "mcp>=2.3,<3" python tests/usecases/probe_prefill.py 60000 90000 120000
"""
import pathlib
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import eval_usecases as ev  # noqa: E402
import httpx  # noqa: E402

LA = pathlib.Path(r"D:\llm\logs\last-activity")
SHARED = r"(Get-Counter '\GPU Adapter Memory(*)\Shared Usage').CounterSamples | Measure-Object CookedValue -Sum | % Sum"
peak = {"shared": 0.0, "min_free": 1e9}
FREE = r"(Get-Counter '\Memory\Available MBytes').CounterSamples[0].CookedValue"
done = threading.Event()


def watch():
    while not done.is_set():
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command", SHARED], capture_output=True, text=True,
                                 timeout=20).stdout.strip()
            peak["shared"] = max(peak["shared"], float(out or 0) / 1e9)
            free = subprocess.run(["powershell", "-NoProfile", "-Command", FREE], capture_output=True, text=True,
                                  timeout=20).stdout.strip()
            peak["min_free"] = min(peak["min_free"], float(free or 1e9) / 1024)
        except Exception:  # noqa: BLE001
            pass
        LA.touch()  # heartbeat so idle-watch doesn't stop the server mid-probe
        done.wait(15)


def main():
    threading.Thread(target=watch, daemon=True).start()
    for size in [int(x) for x in sys.argv[1:]] or [60000]:
        text, _ = ev.haystack(size)
        t0 = time.time()
        r = httpx.post(f"{ev.mod.LLM_URL}/completion",
                       json={"prompt": text, "n_predict": 1, "cache_prompt": False}, timeout=7200).json()
        t = r.get("timings", {})
        print(f"{size}: {t.get('prompt_n')} tok, {t.get('prompt_per_second', 0):.0f} tok/s, "
              f"{time.time() - t0:.0f}s wall, peak shared {peak['shared']:.2f} GB, min free RAM {peak['min_free']:.1f} GB", flush=True)
    done.set()


if __name__ == "__main__":
    main()
