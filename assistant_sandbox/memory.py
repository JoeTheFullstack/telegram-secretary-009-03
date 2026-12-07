r'''Structured long-term memory for the local assistant (English pipeline).

Replaces the old flat notes.json (["note1", "note2"]) with records:

    {"id": 1, "created_at": "...", "topic": "invoices",
     "content": "...", "source": "example2.xlsx", "tags": ["finance"]}

Design choices:
  * One JSON file, written atomically (temp file + replace) so a crash cannot
    truncate memory.
  * Old plain-string files are migrated automatically on first read.
  * Search is keyword + tag based (no embeddings yet); results are ranked by
    keyword hits then recency.
  * "preferences" is a separate keyed store for durable settings such as the
    answer language or report format, so they never get mixed with notes.
'''
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
MEMORY_FILE = BASE_DIR / "memory.json"
MAX_NOTES = 500
MAX_CONTENT = 2000

_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is", "are",
    "was", "were", "it", "this", "that", "with", "as", "at", "by", "be", "from",
    "what", "which", "who", "how", "when", "where", "do", "does", "did", "i",
    "you", "we", "me", "my", "our", "your", "about", "please", "tell",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _empty() -> dict:
    return {"version": 2, "notes": [], "preferences": {}, "next_id": 1}


def _load_raw() -> dict:
    """Load memory, migrating the legacy list-of-strings format."""
    if not MEMORY_FILE.exists():
        return _empty()
    try:
        data = json.loads(MEMORY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty()

    # Legacy format: ["note one", "note two"]
    if isinstance(data, list):
        store = _empty()
        legacy = [str(item).strip() for item in data if str(item).strip()]
        for index, text in enumerate(legacy, start=1):
            store["notes"].append({
                "id": index, "created_at": _now(), "topic": "",
                "content": text[:MAX_CONTENT], "source": "", "tags": [],
            })
        store["next_id"] = len(legacy) + 1
        return store

    if not isinstance(data, dict):
        return _empty()
    store = _empty()
    store.update({k: v for k, v in data.items() if k in store})
    if not isinstance(store["notes"], list):
        store["notes"] = []
    if not isinstance(store["preferences"], dict):
        store["preferences"] = {}
    store["next_id"] = max(1, int(store.get("next_id") or 1))
    return store


def _save_raw(store: dict) -> None:
    """Atomic write: never leave a half-written memory file."""
    if len(store["notes"]) > MAX_NOTES:
        store["notes"] = store["notes"][-MAX_NOTES:]
    MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=str(MEMORY_FILE.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(store, handle, ensure_ascii=False, indent=2)
        os.replace(tmp_path, MEMORY_FILE)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _keywords(text: str) -> list:
    words = re.findall(r"[a-z0-9\u0600-\u06FF_]+", (text or "").lower())
    return [w for w in words if len(w) > 2 and w not in _STOPWORDS]


def _as_tags(value) -> list:
    if value is None:
        return []
    if isinstance(value, str):
        return [t.strip().lower() for t in value.split(",") if t.strip()]
    return [str(t).strip().lower() for t in value if str(t).strip()]


# ---------------------------------------------------------------- public API

def all_notes() -> list:
    return _load_raw()["notes"]


def remember(note: str, topic: str = "", source: str = "", tags=None) -> str:
    """Save a durable note.

    Args:
        note: The fact to remember (keep it short and specific).
        topic: Optional short category, e.g. "invoices" or "client acme".
        source: Optional file or origin the note came from.
        tags: Optional list of labels (or a comma-separated string).
    """
    text = (note or "").strip()
    if not text:
        return "Error: note is empty."
    if len(text) > MAX_CONTENT:
        return f"Error: note too long ({len(text)} chars, max {MAX_CONTENT})."

    store = _load_raw()
    tag_list = _as_tags(tags)
    # Skip exact duplicates so repeated requests do not pile up.
    for existing in store["notes"]:
        if existing["content"].strip().lower() == text.lower() and \
                existing.get("topic", "") == (topic or "").strip():
            return f"Already remembered (id {existing['id']})."

    new_id = store["next_id"]
    store["notes"].append({
        "id": new_id,
        "created_at": _now(),
        "topic": (topic or "").strip(),
        "content": text,
        "source": (source or "").strip(),
        "tags": tag_list,
    })
    store["next_id"] = new_id + 1
    _save_raw(store)
    return f"Remembered (id {new_id})."


def forget(note_id) -> str:
    """Delete a note by id. Callers must confirm with the user first."""
    try:
        wanted = int(note_id)
    except (TypeError, ValueError):
        return "Error: id must be an integer."
    store = _load_raw()
    remaining = [n for n in store["notes"] if n["id"] != wanted]
    if len(remaining) == len(store["notes"]):
        return f"Error: no note with id {wanted}."
    store["notes"] = remaining
    _save_raw(store)
    return f"Deleted note {wanted}."


def recall_notes(query: str = "", max_results: int = 10, tag: str = "") -> str:
    """Search saved notes by keyword, tag or topic. Empty query returns recent notes.

    Args:
        query: Keywords to look for in the note text, topic or tags.
        max_results: Maximum number of notes to return (1-20).
        tag: Optional exact tag filter, e.g. "invoice".
    """
    try:
        store = _load_raw()
        notes = store["notes"]
        words = _keywords(query)
        wanted_tag = (tag or "").strip().lower()
        scored = []
        for note in notes:
            if wanted_tag and wanted_tag not in [t.lower() for t in note.get("tags", [])]:
                continue
            haystack = " ".join([note.get("content", ""), note.get("topic", ""),
                                 note.get("source", ""), " ".join(note.get("tags", []))]).lower()
            if words:
                hits = sum(1 for w in words if w in haystack)
                if hits == 0:
                    continue
            else:
                hits = 0
            scored.append((hits, note.get("created_at", ""), note))

        if not scored:
            return "No matching notes found." if (words or wanted_tag) else "No notes saved yet."

        scored.sort(key=lambda item: (item[0], item[1]))
        count = max(1, min(int(max_results or 10), 20))
        chosen = scored[-count:]

        lines = []
        for _, _, note in chosen:
            meta = f"#{note['id']}"
            if note.get("topic"):
                meta += f" [{note['topic']}]"
            if note.get("tags"):
                meta += f" ({', '.join(note['tags'])})"
            if note.get("source"):
                meta += f" from {note['source']}"
            lines.append(f"{meta}: {note.get('content', '')[:400]}")
        return "\n".join(lines)
    except (OSError, ValueError, TypeError) as exc:
        return f"Error reading notes: {exc}"


def list_notes(limit: int = 10) -> str:
    """List the most recent notes with their ids."""
    return recall_notes(query="", max_results=limit)


def get_preference(key: str) -> str:
    return str(_load_raw()["preferences"].get((key or "").strip().lower(), ""))


def set_preference(key: str, value: str) -> str:
    """Store a durable preference, e.g. set_preference("language", "English")."""
    clean_key = (key or "").strip().lower()
    if not clean_key:
        return "Error: preference key is empty."
    store = _load_raw()
    store["preferences"][clean_key] = str(value or "").strip()
    _save_raw(store)
    return f"Preference '{clean_key}' saved."


def preferences_summary(limit: int = 20) -> str:
    prefs = _load_raw()["preferences"]
    if not prefs:
        return ""
    items = list(prefs.items())[:limit]
    return "; ".join(f"{k}={v}" for k, v in items)


def answer_from_memory(query: str, max_results: int = 5) -> str:
    """Return matching notes as plain sentences, suitable to show a user.

    recall_notes() returns a compact store format ("#1 [topic]: text") that is
    good for the model but ugly in a chat. This returns readable lines and says
    so explicitly when nothing matches.
    """
    try:
        store = _load_raw()
        words = _keywords(query)
        if not words:
            return "No matching notes found."
        scored = []
        for note in store["notes"]:
            haystack = " ".join([note.get("content", ""), note.get("topic", ""),
                                 note.get("source", ""), " ".join(note.get("tags", []))]).lower()
            hits = sum(1 for w in words if w in haystack)
            if hits:
                scored.append((hits, note.get("created_at", ""), note))
        if not scored:
            return "No matching notes found."
        scored.sort(key=lambda item: (item[0], item[1]))
        chosen = scored[-max(1, min(int(max_results or 5), 20)):]
        lines = []
        for _, _, note in chosen:
            text = note.get("content", "").strip()
            lines.append(text if text.endswith((".", "!", "?", "\u061f")) else text + ".")
        return "\n".join(lines)
    except (OSError, ValueError, TypeError) as exc:
        return f"Error reading notes: {exc}"
