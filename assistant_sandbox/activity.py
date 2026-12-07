"""Append-only JSONL log of tool calls, for the "Activity" window.

One event per line makes the file easy to tail while it is being written, and
easy to inspect by hand. Logging must never break an answer, so every function
here swallows its own errors.

Event shape:
    {"ts": "2026-12-06T23:10:00", "event": "tool", "tool": "read_file",
     "args": {"path": "example.xlsx"}, "ok": true, "ms": 12,
     "paths": ["E:\\\\p\\\\example.xlsx"], "summary": "File: example.xlsx ..."}
"""
import json
import threading
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = PROJECT_ROOT / "logs"
LOG_FILE = LOG_DIR / "tool_events.jsonl"

MAX_BYTES = 5 * 1024 * 1024
MAX_VALUE_CHARS = 120
MAX_SUMMARY_CHARS = 400
MAX_PATHS = 5

PATH_KEYS = ("path", "file", "folder", "subdirectory", "directory", "name")

_lock = threading.Lock()


def _clean_arguments(arguments) -> dict:
    """Small, JSON-safe copy of the tool arguments (values truncated)."""
    cleaned = {}
    if not isinstance(arguments, dict):
        return cleaned
    for key, value in arguments.items():
        if value is None:
            continue
        text = value if isinstance(value, (int, float, bool)) else str(value)
        if isinstance(text, str):
            text = text.replace("\n", " ")
            if len(text) > MAX_VALUE_CHARS:
                text = text[:MAX_VALUE_CHARS] + "..."
        cleaned[str(key)] = text
    return cleaned


def resolve_paths(arguments, root) -> list:
    """Absolute paths the call most likely touched, resolved against `root`."""
    found = []
    if isinstance(arguments, dict) and root:
        for key in PATH_KEYS:
            value = arguments.get(key)
            if not isinstance(value, str) or not value.strip():
                continue
            candidate = value.strip()
            try:
                found.append(str((Path(root) / candidate).resolve()))
            except Exception:
                found.append(candidate)
    unique = []
    for item in found:
        if item not in unique:
            unique.append(item)
    return unique[:MAX_PATHS]


def _append(event: dict) -> None:
    line = json.dumps(event, ensure_ascii=False)
    with _lock:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        try:
            if LOG_FILE.exists() and LOG_FILE.stat().st_size > MAX_BYTES:
                LOG_FILE.replace(LOG_DIR / "tool_events.1.jsonl")
        except OSError:
            pass
        with open(LOG_FILE, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def log_tool_call(tool: str, arguments, result, ok: bool = True,
                  duration_ms: float = 0, root=None) -> None:
    """Record one tool call. Never raises."""
    try:
        summary = str(result or "").replace("\n", " / ")
        if len(summary) > MAX_SUMMARY_CHARS:
            summary = summary[:MAX_SUMMARY_CHARS] + "..."
        event = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "event": "tool",
            "tool": str(tool),
            "args": _clean_arguments(arguments),
            "ok": bool(ok),
            "ms": int(duration_ms),
            "paths": resolve_paths(arguments, root),
            "summary": summary,
        }
        _append(event)
    except Exception:
        return


def log_event(event: str, **fields) -> None:
    """Record a non-tool event (e.g. a model turn). Never raises."""
    try:
        record = {"ts": datetime.now().isoformat(timespec="seconds"),
                  "event": str(event)}
        for key, value in fields.items():
            if isinstance(value, (int, float, bool)) or value is None:
                record[key] = value
            else:
                text = str(value).replace("\n", " ")
                record[key] = text[:MAX_VALUE_CHARS]
        _append(record)
    except Exception:
        return


def read_events(path=None, tail: int = 0) -> list:
    """Parse the log file into dicts. Malformed lines are skipped."""
    target = Path(path) if path else LOG_FILE
    if not target.exists():
        return []
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    if tail:
        lines = lines[-tail:]
    events = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            events.append(parsed)
    return events
