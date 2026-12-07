# Portable deployment and second-computer test

## Before moving
1. Run `python tools/backup_project.py` from the project root.
2. Keep the generated ZIP on a second disk or secure cloud location.
3. Do not copy `config.env` into a shared archive. If its token was ever shared, revoke it with BotFather and issue a new one.

## On the second computer
1. Extract the ZIP to a path containing spaces if desired (for example `D:\Apps\Sherkat Test`).
2. Install a compatible Python version and dependencies: `python -m pip install ollama pandas openpyxl`.
3. Install Ollama, start its service, and pull/import the exact model tags used by `assistant_sandbox/config.json` or the built-in profiles.
4. Copy `telegram_secretary/config.example.env` to `telegram_secretary/config.env`; enter a NEW test bot token and test admin chat ID. Never run two polling instances with the same token.
5. If the company data is elsewhere, set `SHERKAT_DATA_DIR` to that folder. Otherwise the extracted project root is used.
6. Run offline tests: `python assistant_sandbox/test_assistant.py`, `python telegram_secretary/test_properties.py`, `python telegram_secretary/test_bot.py`.
7. Run `python telegram_secretary/panel.py`, click **Test model**, then **Start**. Test admin and customer accounts.
8. Click **Stop** and verify `ollama ps` no longer lists resident models. Close the panel and check `ollama ps` again. The Ollama service remains running; only model weights should unload.
9. Repeat after reboot. Confirm the project works from the new drive/path and no source file contains a fixed old drive path.

## Rollback
Keep the original extracted project untouched until all tests pass on the second computer. Restore by extracting the last known-good backup to a new directory; do not overwrite the only working copy.
