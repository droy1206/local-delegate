@echo off
rem SPDX-License-Identifier: AGPL-3.0-or-later
rem Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-llm.ps1" %*
