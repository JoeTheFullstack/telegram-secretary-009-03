"""Create a portable, timestamped project backup ZIP.

Secrets (config.env) are deliberately excluded. SQLite is copied using the
SQLite backup API so the archive is consistent even if the bot is running.
Run: python tools/backup_project.py
"""
from __future__ import annotations
import datetime as dt
import os
import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKUP_DIR = PROJECT_ROOT / "backups"
EXCLUDED_DIRS = {".git", "__pycache__", ".pytest_cache", "backups"}
EXCLUDED_NAMES = {"config.env", "panel_bot.log", "telegram_secretary.zip"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo"}


def _copy_project(stage: Path) -> None:
    for source in PROJECT_ROOT.rglob("*"):
        rel = source.relative_to(PROJECT_ROOT)
        if any(part in EXCLUDED_DIRS for part in rel.parts):
            continue
        if source.name in EXCLUDED_NAMES or source.suffix.lower() in EXCLUDED_SUFFIXES:
            continue
        # Exclude temporary Office lock files.
        if source.name.startswith("~$"):
            continue
        target = stage / rel
        if source.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.name == "secretary.sqlite3":
            src_db = sqlite3.connect(str(source))
            try:
                dst_db = sqlite3.connect(str(target))
                try:
                    src_db.backup(dst_db)
                finally:
                    dst_db.close()
            finally:
                src_db.close()
        else:
            shutil.copy2(source, target)


def main() -> None:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    archive = BACKUP_DIR / f"sherkat_backup_{stamp}.zip"
    with tempfile.TemporaryDirectory(prefix="sherkat_backup_") as temp:
        stage = Path(temp) / PROJECT_ROOT.name
        stage.mkdir()
        _copy_project(stage)
        (stage / "BACKUP_README.txt").write_text(
            "Portable project backup.\n"
            "Sensitive telegram_secretary/config.env was intentionally excluded.\n"
            "On the destination computer: install Python dependencies, install/start Ollama,\n"
            "copy config.example.env to config.env and enter a NEW valid bot token locally.\n"
            "If company data is outside the project folder, set SHERKAT_DATA_DIR.\n"
            "Run the offline tests before starting the bot.\n",
            encoding="utf-8")
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for file in stage.rglob("*"):
                if file.is_file():
                    zf.write(file, file.relative_to(stage.parent))
    print(f"Backup created: {archive}")
    print(f"Size: {archive.stat().st_size:,} bytes")
    print("config.env was excluded; configure credentials separately on each computer.")

if __name__ == "__main__":
    main()
