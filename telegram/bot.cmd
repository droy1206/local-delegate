@echo off
rem Telegram bridge to the local model. See bot.py for setup. Ctrl+C stops it.
uv run --quiet --no-project --with playwright --with truststore --with pypdfium2 --with pillow python "%~dp0bot.py" %*
