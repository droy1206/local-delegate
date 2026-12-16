# Contributing

## Branches

| Branch | What it is |
|---|---|
| `main` | Released code. Only fast-forwarded from `staging` once the checks below pass. |
| `staging` | Where changes land first. **Open pull requests against `staging`.** |

Changes move one way: feature branch → `staging` → `main`. Nothing is committed to `main` directly, so `main` never
has a commit that hasn't been tested on `staging`.

```powershell
git switch staging; git pull
git switch -c my-change            # work, commit
git push -u origin my-change       # open a PR into staging
```

Promoting (maintainer), once `staging` has passed the checks:

```powershell
git switch main; git pull; git merge --ff-only origin/staging; git push
```

## Checks before promoting

They run offline (fake Telegram, scripted model) and write only to a temp folder:

```powershell
uv run --no-project python -I tests\test_telegram_bot.py
uv run --quiet --script tests\test_gate.py
uv run --quiet --no-project --with playwright --with truststore python -I tests\test_web.py
python tests\test_schedtime.py
```

Changes to `start-llm.ps1` or the model flags also need a real start (`start-llm.cmd`: the OK line, no spill) and,
for speed claims, a `bench.ps1` run with the numbers in the pull request.

## Rules

- **License:** contributions are accepted under AGPL-3.0-or-later. New source files start with
  `# SPDX-License-Identifier: AGPL-3.0-or-later`.
- **No secrets or personal data** in commits: tokens, keys, Telegram IDs, chats, real names or documents. Test
  fixtures must be made up.
- **Logs never record message text.** Keep it that way in any new log line.
- Safety-relevant changes (modes, taint, path and data-leaving checks in `telegram/modes.py`, `reach.py`,
  `tools.py`) need a test for the trick they stop and for an everyday command they must still allow.
