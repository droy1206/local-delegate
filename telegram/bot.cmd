@rem SPDX-License-Identifier: AGPL-3.0-or-later
@rem Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
@echo off
rem Telegram bridge to the local model. See bot.py for setup. Ctrl+C stops it.
uv run --quiet --no-project --with playwright --with truststore --with pypdfium2 --with pillow python "%~dp0bot.py" %*
