import json
import os
import re
import time
from pathlib import Path

from ollama import chat

import pandas as pd

try:  # Package import is the supported path; fallback keeps direct CLI execution working.
    from . import config, memory
except ImportError:  # pragma: no cover - direct `python assistant.py`
    import config
    import memory

# The company-data root defaults to the project directory, not a drive letter.
# Set SHERKAT_DATA_DIR when company files live elsewhere.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
ROOT = Path(os.environ.get("SHERKAT_DATA_DIR", str(PROJECT_ROOT))).expanduser().resolve()
DATA_DIR = Path(__file__).resolve().parent
MEMORY_FILE = DATA_DIR / "notes.json"  # legacy; memory.py owns memory.json
TEXT_SUFFIXES = {".txt", ".md", ".csv", ".json", ".py"}
MAX_RESULTS = 20
MAX_CHARS = 3000
# Display name for compatibility; the real model/options come from config.py.
MODEL = config.resolve("assistant")["name"]
SESSION_FILE = DATA_DIR / "assistant_session.json"
MAX_TURNS = 6  # Retain the last six user requests and their tool results.
SYSTEM_PROMPT = (
    f"You are a local assistant for files in {ROOT}. "
    "Use tools to check files; do not invent file contents. "
    "Use read_excel for Excel, and search_files/read_file for text. "
    "Memory tools: remember(note, topic, source, tags) saves a durable fact; "
    "recall_notes(query) searches saved facts; list_notes shows recent ones. "
    "Call recall_notes when the user asks about something remembered earlier. "
    "Save with remember only when the user asks you to remember something. "
    "IMPORTANT: when the user names a file, always call a tool for THAT file before answering, "
    "even if a previous answer in this conversation mentioned a different file. "
    "Earlier assistant messages may be wrong; never copy facts from them without re-checking. "
    "Answer in English. Do not guess a sheet name; either omit it "
    "or use one returned by the tool. "
    "If the user asks about a fact, figure or decision WITHOUT naming a file, "
    "call recall_notes first and answer from memory; do not invent a file name "
    "and do not call read_excel for a file the user did not mention."
)


def fresh_messages() -> list:
    return [{"role": "system", "content": SYSTEM_PROMPT}]


def load_session() -> list:
    if not SESSION_FILE.exists():
        return fresh_messages()
    try:
        data = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, list) or any(not isinstance(m, dict) for m in data):
            raise ValueError("Invalid session format")
        return [fresh_messages()[0]] + [m for m in data if m.get("role") != "system"]
    except (OSError, ValueError, TypeError) as exc:
        print(f"[session] Could not resume: {exc}")
        return fresh_messages()


def save_session(messages: list) -> None:
    temp = SESSION_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(messages, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(SESSION_FILE)


def trim_history(messages: list) -> None:
    """Keep the context small and stop stale file data from poisoning answers.

    Everything older than the previous user turn loses:
      1. tool messages (huge Excel dumps), and
      2. assistant answers that were produced after a tool call. Small models
         quote those sentences verbatim ("file X has 3 rows, Unnamed: 0 ...")
         and then answer about the wrong file without calling a tool.
    Only the current turn keeps its tool data.
    """
    user_indices = [i for i, m in enumerate(messages) if m.get("role") == "user"]
    if len(user_indices) > MAX_TURNS:
        del messages[1:user_indices[-MAX_TURNS]]
        user_indices = [i for i, m in enumerate(messages) if m.get("role") == "user"]
    if len(user_indices) < 2:
        return
    cutoff = user_indices[-2]          # start of the previous turn
    seen_tool = False
    for i in range(1, cutoff):
        m = messages[i]
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            seen_tool = True
        elif role == "tool":
            m["content"] = "[old tool output removed]"
            seen_tool = True
        elif role == "assistant" and seen_tool:
            m["content"] = "[earlier answer based on removed tool data]"
            seen_tool = False
        elif role == "user":
            seen_tool = False


def load_notes() -> list:
    """Return note records from the structured memory store."""
    return memory.all_notes()


def recall_notes(query: str = "", max_results: int = 10, tag: str = "") -> str:
    """Search saved notes. Empty query returns the most recent notes.

    Args:
        query: Keywords about the topic you are looking for (English text is fine).
        max_results: Maximum number of notes to return (1-20).
        tag: Optional exact tag filter, e.g. "invoice".
    """
    return memory.recall_notes(query=query, max_results=max_results, tag=tag)


def safe_path(relative: str) -> Path:
    path = (ROOT / relative).resolve()
    if not path.is_relative_to(ROOT):
        raise ValueError(f"Path is outside the allowed data directory: {ROOT}")
    # The portable default root is the project directory. Never expose credentials
    # or internal databases through the file-agent tools, even when they sit below it.
    protected_names = {"config.env", ".env", "secretary.sqlite3"}
    protected_suffixes = {".sqlite3", ".db", ".pem", ".key"}
    if any(part.lower() in protected_names for part in path.parts):
        raise PermissionError("Access to configuration, credential, and database files is blocked")
    if path.suffix.lower() in protected_suffixes:
        raise PermissionError("Access to configuration, credential, and database files is blocked")
    return path


def _clean_dir_arg(*candidates) -> str:
    """Pick the first usable folder argument and normalise invented paths.

    Models send nulls, empty strings and made-up roots like "/home/user".
    Such a value is treated as "the project root" rather than rejected.
    """
    for value in candidates:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "."


def list_files(subdirectory: str = ".", path: str = None, folder: str = None) -> str:
    """List files and folders directly inside a folder.

    Args:
        subdirectory: Folder path relative to the configured company-data directory. Use "." for the main folder.
        path: Alias for subdirectory (models often send this name instead).
        folder: Alias for subdirectory.
    """
    subdirectory = _clean_dir_arg(subdirectory, path, folder)
    # Treat a non-Windows root (e.g. "/home/user/documents") as the project root.
    if subdirectory.startswith("/") and not subdirectory.startswith("/sherkat"):
        subdirectory = "."
    try:
        folder_path = safe_path(subdirectory)
    except ValueError as e:
        return f"Error: {e}"

    if not folder_path.is_dir():
        return f"Error: '{subdirectory}' is not a folder."

    items = []
    for item in sorted(folder_path.iterdir()):
        if item.name.lower() in {"config.env", ".env", "secretary.sqlite3"} or item.suffix.lower() in {".sqlite3", ".db", ".pem", ".key"}:
            continue
        if item.is_dir():
            items.append(item.name + "/")
        else:
            items.append(f"{item.name} ({item.stat().st_size} bytes)")
    rel = folder_path.relative_to(ROOT)
    location = str(ROOT) if str(rel) == "." else str(ROOT / rel)
    header = f"Folder: {location} (report paths exactly as shown here)\n"
    return header + "\n".join(items) if items else "No files found."


def search_files(query: str) -> str:
    """Search text files for lines containing a word or phrase.

    Args:
        query: Word or phrase to search for.
    """
    query = query.strip().lower()
    if not query:
        return "Error: empty search query."

    matches = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if query in line.lower():
                matches.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()[:160]}")
                if len(matches) >= MAX_RESULTS:
                    return "\n".join(matches) + "\n[Stopped at result limit.]"
    return "\n".join(matches) or f"No results for '{query}'."


def read_file(path: str, start_line: int = 1, max_lines: int = 40) -> str:
    """Read part of a text file with line numbers.

    Args:
        path: File path relative to the configured company-data directory.
        start_line: First line to read, starting from 1.
        max_lines: Maximum number of lines to return.
    """
    try:
        file = safe_path(path)
    except ValueError as e:
        return f"Error: {e}"

    if not file.is_file() or file.suffix.lower() not in TEXT_SUFFIXES:
        return f"Error: '{path}' is not a readable text file."

    lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(int(start_line), 1)
    chunk = lines[start - 1:start - 1 + int(max_lines)]

    if not chunk:
        return f"No lines at that position. File has {len(lines)} lines."

    numbered = "\n".join(f"{start + i}: {line}" for i, line in enumerate(chunk))
    return numbered + f"\n[Lines {start}-{start + len(chunk) - 1} of {len(lines)}]"


def _looks_like_header(row, columns):
    """Decide whether the first non-empty row is a header row.

    A header row is mostly text, has no empty cells, and its cells are all
    distinct. Invoice-style sheets start with an item name plus numbers, so
    they are treated as data and read with header=None.
    """
    values = [v for v in row if not pd.isna(v)]
    if len(values) != columns:
        return False
    if len({str(v).strip() for v in values}) != len(values):
        return False
    numbers = sum(1 for v in values
                  if isinstance(v, (int, float)) and not isinstance(v, bool))
    return numbers <= max(1, columns // 3)


def _describe_columns(df, has_header):
    """Give headerless columns meaningful names using role detection.

    A 1.5B-4B model cannot map "col3: sum=13" to "quantity". Naming columns by
    their inferred role (name / unit price / quantity / line total) makes the
    tool output directly usable in the final answer.
    """
    import re
    roles = {}
    for pos, name in enumerate(df.columns):
        series = df[name].dropna()
        series = series[series.astype(str).str.strip() != ""]
        if len(series) == 0:
            continue
        cleaned = series.astype(str).str.replace(",", "", regex=False).str.strip()
        numeric = cleaned[cleaned.str.fullmatch(r"-?\d+(\.\d+)?")]
        is_numeric = len(numeric) == len(series)
        roles[pos] = (str(name), is_numeric, numeric.astype(float) if is_numeric else None)
    if has_header:
        return [str(c) for c in df.columns], []

    labels = {}
    numeric_positions = [p for p, (_, num, _) in roles.items() if num]
    # First non-numeric column is the item/label column.
    for pos, (name, is_numeric, _) in roles.items():
        if not is_numeric:
            labels[pos] = "name"
            break
    if numeric_positions:
        labels[numeric_positions[0]] = "unit_price"
        if len(numeric_positions) > 1:
            labels[numeric_positions[1]] = "quantity"
        if len(numeric_positions) > 2:
            labels[numeric_positions[-1]] = "line_total"
    for pos in range(len(df.columns)):
        labels.setdefault(pos, "col%d" % (pos + 1))

    hints = []
    if "unit_price" in labels.values() and "quantity" in labels.values():
        hints.append("This sheet looks like an invoice/price list: "
                     "name, unit_price, quantity, line_total.")
    ordered = [labels[p] for p in range(len(df.columns))]
    return ordered, hints


def _format_excel_section(sheet_name, df, max_rows, has_header):
    lines = ["\nSheet: " + str(sheet_name),
             "Rows: %d, Columns: %d" % (len(df), len(df.columns))]
    names, hints = _describe_columns(df, has_header)
    if has_header:
        lines.append("Columns: " + ", ".join(names))
    else:
        lines.append("Header: none detected (first row is data). "
                     "Columns are labelled by inferred role.")
        lines.append("Columns: " + ", ".join(names))
        lines.extend(hints)
    shown = df.head(int(max_rows)).copy()
    shown.columns = names
    shown = shown.astype(object).fillna("")
    lines.append("Sample rows (%d of %d):" % (len(shown), len(df)))
    lines.append(shown.to_string(index=False)[:MAX_CHARS])
    return "\n".join(lines)


def _numeric_totals(df, labels):
    """Find all-numeric columns and report sum/min/max using friendly labels."""
    results = []
    for pos, name in enumerate(df.columns):
        series = df[name].dropna()
        series = series[series.astype(str).str.strip() != ""]
        if len(series) < 2:
            continue
        cleaned = series.astype(str).str.replace(",", "", regex=False).str.strip()
        numeric = cleaned[cleaned.str.fullmatch(r"-?\d+(\.\d+)?")]
        if len(numeric) == len(series):
            values = numeric.astype(float)
            label = labels[pos] if pos < len(labels) else str(name)
            results.append((label, values.sum(), values.min(), values.max()))
    return results


def read_excel(path: str, sheet: str = "", max_rows: int = 10) -> str:
    """Read an Excel file: sheets, shape, columns, sample rows and numeric totals.

    Detects whether each sheet has a header row. Invoice-style sheets without a
    header are read with header=None so item names are not lost.

    Args:
        path: Excel file path, relative to the configured company-data directory (e.g. example.xlsx) or absolute inside it.
        sheet: Optional sheet name. Leave empty to summarize all sheets.
        max_rows: Maximum number of sample rows to return.
    """
    try:
        file = safe_path(path)
    except ValueError as e:
        return f"Error: {e}"
    except ImportError:
        return "Error: pandas is not installed. Run: pip install pandas openpyxl"

    if not file.is_file():
        return f"Error: file '{path}' does not exist."

    # Use a context manager so the underlying file handle is always closed;
    # otherwise the workbook stays locked on Windows.
    try:
        with pd.ExcelFile(file) as excel:
            all_sheets = list(excel.sheet_names)
            return _read_excel_sheets(path, file, excel, all_sheets, sheet, max_rows)
    except Exception as e:
        return f"Error reading Excel file: {e}"


def _read_excel_sheets(path, file, excel, all_sheets, sheet, max_rows):
    targets = all_sheets
    note = ""
    wanted = str(sheet or "").strip()
    if wanted:
        if wanted in all_sheets:
            targets = [wanted]
        else:
            # Models often invent a sheet name (e.g. "Factor" / "فروش").
            # Do not fail the whole call: read all sheets and say what happened.
            note = (f"Note: requested sheet '{wanted}' does not exist; "
                    f"read all sheets instead ({', '.join(all_sheets)}).\n")

    output = [f"Excel file: {path}",
              f"Sheets (use these exact names): {', '.join(all_sheets)}"]
    if note:
        output.append(note.strip())

    for sheet_name in targets:
        raw = pd.read_excel(excel, sheet_name=sheet_name, header=None)
        raw = raw.dropna(how="all").reset_index(drop=True)
        if raw.empty:
            output.append(f"\nSheet: {sheet_name}\nEmpty sheet.")
            continue
        has_header = _looks_like_header(raw.iloc[0].tolist(), len(raw.columns))
        if has_header:
            df = pd.read_excel(excel, sheet_name=sheet_name)
            df = df.dropna(how="all").reset_index(drop=True)
        else:
            df = raw
        section = _format_excel_section(sheet_name, df, max_rows, has_header)
        labels = _describe_columns(df, has_header)[0]
        totals = _numeric_totals(df, labels)
        if totals:
            section += "\nNumeric columns (sum | min | max):"
            for label, total, lo, hi in totals:
                section += "\n  %s: sum=%g | min=%g | max=%g" % (label, total, lo, hi)
            for label, total, lo, hi in totals:
                if label == "line_total":
                    section += "\nGrand total (line_total column): %g" % total
            # Small models misread the sample table; state zero rows explicitly.
            if "quantity" in labels:
                qpos = labels.index("quantity")
                name_pos = labels.index("name") if "name" in labels else None
                try:
                    qvals = pd.to_numeric(df.iloc[:, qpos], errors="coerce").fillna(0)
                    zero = df.loc[qvals == 0]
                    if len(zero):
                        if name_pos is not None and zero.shape[1] > name_pos:
                            names = ", ".join(str(v) for v in zero.iloc[:, name_pos].tolist())
                        else:
                            names = "%d rows" % len(zero)
                        section += "\nZero-quantity items (%d): %s" % (len(zero), names)
                    else:
                        section += "\nZero-quantity items (0): none"
                except Exception:
                    pass
        output.append(section)

    return "\n".join(output)


def remember(note: str, topic: str = "", source: str = "", tags: str = "") -> str:
    """Save a durable fact for future sessions.

    Args:
        note: The fact to remember, stated in one short sentence.
        topic: Optional short category, e.g. "invoices".
        source: Optional file name the fact came from.
        tags: Optional comma-separated labels, e.g. "finance,invoice".
    """
    return memory.remember(note, topic=topic, source=source, tags=tags)


def list_notes(limit: int = 10) -> str:
    """List the most recent saved notes with their ids and topics.

    Args:
        limit: Maximum number of notes to show (1-20).
    """
    return memory.list_notes(limit=limit)


def save_preference(key: str, value: str) -> str:
    """Store a durable preference for future sessions.

    Args:
        key: Short preference name, e.g. "language" or "report_format".
        value: The value to store, e.g. "English" or "table".
    """
    return memory.set_preference(key, value)


TOOLS = {
    "list_files": list_files,
    "search_files": search_files,
    "read_file": read_file,
    "read_excel": read_excel,
    "remember": remember,
    "recall_notes": recall_notes,
    "list_notes": list_notes,
    "save_preference": save_preference,
}


def run_tool(name: str, arguments: dict) -> str:
    function = TOOLS.get(name)
    if function is None:
        message = f"Error: unknown tool '{name}'. Available tools: {', '.join(TOOLS)}."
        _log_activity(name, arguments, message, False, 0)
        return message
    if not isinstance(arguments, dict):
        message = f"Error: arguments for '{name}' must be an object."
        _log_activity(name, {}, message, False, 0)
        return message
    started = time.perf_counter()
    ok = True
    try:
        result = function(**arguments)[:MAX_CHARS]
    except TypeError as e:
        # Models frequently invent argument names. Tell them the real ones so
        # they fix the call instead of retrying the same wrong shape.
        import inspect
        ok = False
        try:
            allowed = ", ".join(inspect.signature(function).parameters)
        except (TypeError, ValueError):
            allowed = "unknown"
        result = (f"Error: wrong arguments for '{name}' ({e}). "
                  f"Use these argument names: {allowed}. Do not retry with the same names.")
    except Exception as e:
        ok = False
        result = f"Error: {e}"
    _log_activity(name, arguments, result, ok, (time.perf_counter() - started) * 1000)
    return result


def _log_activity(name: str, arguments, result: str, ok: bool, duration_ms: float) -> None:
    """Write the call to logs/tool_events.jsonl for the Activity window.

    Optional: a logging failure must never surface as a tool error.
    """
    try:
        try:
            from . import activity
        except ImportError:
            import activity
        activity.log_tool_call(name, arguments, result, ok=ok,
                               duration_ms=duration_ms, root=ROOT)
    except Exception:
        pass


class ModelUnavailable(RuntimeError):
    """Raised when the local model server cannot serve the request."""


def _explain_model_error(exc: Exception, kwargs: dict) -> str:
    """Turn an opaque Ollama failure into an actionable message.

    Ollama returns a bare "503" when a model cannot be loaded (e.g. it does not
    fit in VRAM). Without this, the user only sees "status code: 503".
    """
    model = kwargs.get("model", MODEL)
    text = str(exc)
    lowered = text.lower()
    kind = type(exc).__name__.lower()

    # A dropped connection shows up as an empty message; name the type instead.
    if any(name in kind for name in ("remotedisconnected", "connectionreset",
                                     "connectionaborted", "timeout")):
        return (f"The connection to Ollama was lost while loading '{model}'.\n"
                f"This usually means the model did not fit in memory and the "
                f"process was killed.\n"
                f"Check with:  ollama ps\n"
                f"Then try a smaller profile: /model hermes")
    if "503" in text or "service unavailable" in lowered:
        return (
            f"The local model '{model}' could not be loaded (Ollama returned 503).\n"
            f"Most likely it does not fit in GPU memory. Check with:\n"
            f"    ollama ps\n"
            f"Then try a smaller profile: /model hermes\n"
            f"Or raise the model's offload settings in its Modelfile."
        )
    if "connection" in lowered or "refused" in lowered or "connect" in lowered:
        return ("Ollama does not appear to be running. Start it with:  ollama serve\n"
                f"(model requested: {model})")
    if "not found" in lowered or "404" in text:
        return (f"Model '{model}' is not installed.\n"
                f"Install it with:  ollama pull {model}\n"
                f"Or choose another profile with: /model")
    return f"Model call failed for '{model}': {text or type(exc).__name__}"


def run_turn(messages: list, max_steps: int = 8) -> str:
    for _ in range(max_steps):
        kwargs = config.chat_kwargs("assistant")
        try:
            response = chat(
                messages=messages,
                tools=list(TOOLS.values()),
                **kwargs,
            )
        except Exception as exc:
            raise ModelUnavailable(_explain_model_error(exc, kwargs)) from exc
        messages.append(response.message.model_dump(exclude_none=True))

        if not response.message.tool_calls:
            return response.message.content

        for call in response.message.tool_calls:
            print(f"[tool] {call.function.name} {call.function.arguments}")
            result = run_tool(call.function.name, call.function.arguments)
            messages.append({
                "role": "tool",
                "tool_name": call.function.name,
                "content": result,
            })

    return ("I stopped after too many tool attempts. "
            "Please rephrase the request or name the exact file.")


def explicit_note(user_input: str) -> str | None:
    """Extract an explicit save-note command; other input goes to the model.

    Supports /remember TEXT and "remember that ..." style English prefixes.
    Explicit requests bypass unreliable tool selection.
    """
    value = user_input.strip()
    if value.lower().startswith("/remember") and (len(value) == 9 or value[9].isspace()):
        return value[9:].strip()
    lowered = value.lower()
    for prefix in ("remember that", "remember:", "remember "):
        if lowered.startswith(prefix):
            return value[len(prefix):].strip()
    return None


def is_note_question(user_input: str) -> bool:
    """Route explicit questions about stored notes to the saved data."""
    text = user_input.strip().lower()
    asks = any(word in text for word in ("what", "which", "list", "show", "do you", "did you"))
    about = any(word in text for word in ("note", "notes", "remember", "memory"))
    return asks and about and "?" in text


def show_saved_notes(limit: int = 10) -> str:
    """Show recent notes verbatim; never invent details from chat history."""
    text = memory.list_notes(limit=limit)
    return text


_MEMORY_CUES = ("remember", "memory", "notes", "note", "saved", "recall",
                "did we decide", "what did we", "last time", "before", "earlier")
_FILE_CUES = (".xlsx", ".xls", ".csv", ".txt", ".pdf", ".md", ".py", "file", "sheet",
              "excel", "folder", "directory")


def is_memory_question(user_input: str) -> bool:
    """Detect a question that should be answered from saved notes, not files.

    The local model often reaches for read_excel on questions like
    "What is the Acme invoice total?" because a file tool looks plausible.
    This deterministic check keeps memory recall reliable: it triggers only
    when the text asks about remembered knowledge and names no file.
    """
    text = (user_input or "").strip().lower()
    if not text:
        return False
    if any(cue in text for cue in _FILE_CUES):
        return False
    question = "?" in text or text.startswith(("what", "which", "who", "when", "where",
                                               "how", "do you", "did you", "tell me"))
    if not question:
        return False
    # Explicit memory wording always routes to memory.
    if any(cue in text for cue in _MEMORY_CUES):
        return True
    # Otherwise: a question about a named entity's facts with no file involved
    # ("What is the Acme invoice total?") is a recall question, not a file task.
    return bool(re.search(r"\b(total|amount|price|cost|earn|owe|owing|paid|balance|"
                          r"due|deadline|status|decided|agreed)\b", text))


def record_answer(messages: list, user_input: str, answer: str) -> None:
    messages.extend([{"role": "user", "content": user_input},
                     {"role": "assistant", "content": answer}])
    trim_history(messages)
    try:
        save_session(messages)
    except OSError as exc:
        print(f"[session] Save failed: {exc}")


HELP_TEXT = """Commands:
  /help            show this help
  /notes [N]       list the N most recent notes (default 10)
  /search TEXT     search notes by keyword
  /forget ID       delete a note by its id (asks for confirmation)
  /remember TEXT   save TEXT as a note
  /prefs           show stored preferences
  /model           show the model profile in use and all profiles
  /model NAME      switch model profile for this session
  /model NAME save switch and persist to config.json
  /reset           clear the conversation (notes are kept)
  exit / quit      leave the assistant"""


def _handle_model_command(user_input: str) -> bool:
    """Handle /model. Returns True if the input was handled."""
    global MODEL
    lowered = user_input.lower()
    if lowered != "/model" and not lowered.startswith("/model "):
        return False
    parts = user_input.split()
    if len(parts) == 1:
        print(config.describe())
        return True
    profile = parts[1]
    persist = len(parts) > 2 and parts[2].lower() in {"save", "--save", "-s"}
    message = config.set_active(profile, persist=persist)
    print(message)
    active = config.resolve("assistant")
    MODEL = active["name"]
    print(f"Now using: {active['name']} (ctx={active['num_ctx']}, keep_alive={active['keep_alive']})")
    return True


def _save_conversation(messages: list) -> None:
    trim_history(messages)
    try:
        save_session(messages)
    except OSError as exc:
        print(f"[session] Save failed: {exc}")


def _handle_note_commands(user_input: str, messages: list) -> bool:
    """Handle slash commands that touch memory. Returns True if handled."""
    lowered = user_input.lower()

    if user_input == "/notes" or lowered.startswith("/notes "):
        parts = user_input.split()
        limit = 10
        if len(parts) > 1 and parts[1].isdigit():
            limit = max(1, min(int(parts[1]), 20))
        print("[notes] stored notes:")
        print(memory.list_notes(limit=limit))
        return True

    if lowered.startswith("/search "):
        query = user_input[8:].strip()
        print(f"[notes] search: {query}")
        print(memory.recall_notes(query=query))
        return True

    if lowered.startswith("/forget"):
        parts = user_input.split()
        if len(parts) != 2 or not parts[1].isdigit():
            print("Usage: /forget ID  (use /notes to see ids)")
            return True
        note_id = int(parts[1])
        # Destructive action requires explicit confirmation.
        try:
            confirm = input(f"Delete note #{note_id}? Type yes to confirm: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nCancelled.")
            return True
        if confirm not in {"yes", "y"}:
            print("Cancelled.")
            return True
        print(memory.forget(note_id))
        return True

    if lowered == "/prefs":
        summary = memory.preferences_summary()
        print("[prefs]", summary or "none stored")
        return True

    return False


def main():
    messages = load_session()
    trim_history(messages)
    _active = config.resolve("assistant")
    print(f"Assistant ready ({_active['name']} / profile {_active['profile']}). "
          "Type /help for commands, exit to quit.")

    while True:
        try:
            user_input = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye.")
            break
        if not user_input:
            continue
        if user_input.lower() in {"exit", "quit"}:
            break
        if user_input == "/help":
            print(HELP_TEXT)
            continue
        if _handle_model_command(user_input):
            continue
        if user_input == "/reset":
            messages = fresh_messages()
            save_session(messages)
            print("Conversation cleared; saved notes kept.")
            continue
        if _handle_note_commands(user_input, messages):
            continue

        note = explicit_note(user_input)
        if note is not None:
            if not note:
                print("Agent: note text is empty. Use: /remember your note")
                continue
            try:
                answer = remember(note)
            except (OSError, ValueError) as exc:
                print(f"Agent: could not save the note: {exc}")
                continue
            print(f"Agent: {answer}")
            messages.extend([
                {"role": "user", "content": user_input},
                {"role": "assistant", "content": f"Saved note: {note}"},
            ])
            _save_conversation(messages)
            continue

        if is_note_question(user_input) or is_memory_question(user_input):
            try:
                answer = memory.recall_notes(query=user_input, max_results=8)
            except (OSError, ValueError) as exc:
                print(f"Agent: could not read notes: {exc}")
                continue
            if answer != "No matching notes found.":
                print("[memory] answering from saved notes")
                print("Agent:", answer)
                record_answer(messages, user_input, answer)
                continue
            # Nothing stored matches: fall through to the model.

        messages.append({"role": "user", "content": user_input})
        try:
            answer = run_turn(messages)
        except ModelUnavailable as exc:
            # Actionable message; keep the conversation usable.
            print(f"Agent error: {exc}")
            messages.pop()
            continue
        except Exception as exc:
            print(f"Agent error: {exc}")
            # A failed model call should not leave an unfinished conversation.
            last_user = next((i for i in range(len(messages) - 1, -1, -1)
                              if messages[i].get("role") == "user"), None)
            if last_user is not None:
                del messages[last_user:]
            continue
        print("Agent:", answer)
        _save_conversation(messages)


if __name__ == "__main__":
    main()
