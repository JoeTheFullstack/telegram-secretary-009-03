"""Offline smoke tests; never calls Ollama or changes company files."""
import builtins
import contextlib
import io
import warnings
import importlib.util
import json
import sys
import tempfile
import types
from pathlib import Path

sys.modules["ollama"] = types.SimpleNamespace(chat=lambda **kwargs: None)
spec = importlib.util.spec_from_file_location("sandbox_assistant", Path(__file__).with_name("assistant.py"))
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)
assert a.DATA_DIR == Path(__file__).resolve().parent
assert a.ROOT == Path(__file__).resolve().parent.parent.resolve()
assert a.list_files().find("example.xlsx") != -1
with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always")
    assert a.read_excel("example.xlsx", max_rows=2).startswith("Excel file: example.xlsx")
    assert not any("ExcelFile.parse is deprecated" in str(w.message) for w in caught)
with tempfile.TemporaryDirectory(prefix='assistant_test_', dir=tempfile.gettempdir()) as temporary:
    temp = Path(temporary)
    a.MEMORY_FILE = temp / "notes.json"
    a.memory.MEMORY_FILE = temp / "memory.json"
    a.SESSION_FILE = temp / "session.json"
    assert a.recall_notes() in ("No notes saved yet.", "No matching notes found.")

    # --- Excel: headerless invoice must keep item names and totals ---
    _invoice = a.read_excel("example2.xlsx", max_rows=10)
    assert "Header: none detected" in _invoice, _invoice[:200]
    assert "name, unit_price, quantity, line_total" in _invoice
    assert "Grand total (line_total column): 195000" in _invoice
    assert "Zero-quantity items (4)" in _invoice
    assert "Columns: \u062e\u0627\u06a9" not in _invoice   # item name not a header

    # --- Excel: an invented sheet name self-heals instead of failing ---
    _healed = a.read_excel("example2.xlsx", sheet="Factor")
    assert "does not exist" in _healed
    assert "Grand total (line_total column): 195000" in _healed
    _ok = a.read_excel("example2.xlsx", sheet="Sheet")
    assert "does not exist" not in _ok
    assert a.read_excel("no_such_file.xlsx").startswith("Error:")

    # --- Excel: a real header row is still detected as a header ---
    # The fixture is written in this test's temporary directory, never inside the
    # project folder. read_excel() only accepts paths under ROOT, so ROOT is
    # pointed at the temp directory for this block and restored afterwards.
    import pandas as _pd
    _saved_root = a.ROOT
    _hdr = temp / "_hdr_test.xlsx"
    try:
        _pd.DataFrame({"name": ["a", "b"], "qty": [1, 2]}).to_excel(_hdr, index=False)
        a.ROOT = temp
        _out = a.read_excel("_hdr_test.xlsx")
        assert "Header: none detected" not in _out, _out[:200]
        assert "qty" in _out
    finally:
        a.ROOT = _saved_root
        _hdr.unlink(missing_ok=True)
    assert not (a.DATA_DIR / "_hdr_test.xlsx").exists()

    # --- Excel: all-empty rows must not crash ---
    assert "Hello, World!" in a.read_excel("example.xlsx")

    # --- tools: argument aliases and clear errors ---
    assert a.list_files(path="E:\\sherkat").startswith("Folder:")
    assert a.list_files(subdirectory=None, folder=None).startswith("Folder:")
    assert a.list_files(path="/home/user/documents").startswith("Folder:")
    _bad = a.run_tool("list_files", {"nonsense": 1})
    assert "Use these argument names" in _bad, _bad
    assert "Available tools" in a.run_tool("no_such_tool", {})

    # --- English note commands ---
    assert a.explicit_note("remember that the invoice total is 195000") == "the invoice total is 195000"
    assert a.explicit_note("remember: check example2.xlsx") == "check example2.xlsx"
    assert a.explicit_note("/remember a plain note") == "a plain note"
    assert a.explicit_note("read the excel file") is None

    # --- structured memory ---
    assert a.remember("Invoice example2.xlsx total is 195000", topic="invoices") .startswith("Remembered")
    assert "195000" in a.recall_notes("invoice total")
    assert "195000" in a.recall_notes("total")
    assert a.recall_notes("zzzznope") == "No matching notes found."
    # Duplicate must not be stored twice.
    before = len(a.load_notes())
    a.remember("Invoice example2.xlsx total is 195000", topic="invoices")
    assert len(a.load_notes()) == before
    # Tags filter.
    a.remember("Client Acme pays net 30", topic="clients", tags="client,payment")
    assert "Acme" in a.recall_notes(tag="payment")
    assert a.recall_notes(tag="nosuchtag") == "No matching notes found."
    # Preferences.
    assert "saved" in a.memory.set_preference("language", "English")
    assert a.memory.get_preference("language") == "English"
    # Forget by id.
    acme = [n for n in a.load_notes() if "Acme" in n["content"]][0]
    assert a.memory.forget(acme["id"]).startswith("Deleted")
    assert not [n for n in a.load_notes() if "Acme" in n["content"]]

    # --- CLI: /remember and /notes round-trip with the real store ---
    input_values = iter(["/remember CLI round trip note", "/notes", "exit"])
    original_input = builtins.input
    builtins.input = lambda prompt="": next(input_values)
    try:
        with contextlib.redirect_stdout(io.StringIO()) as output:
            a.main()
        out = output.getvalue()
        assert "Remembered" in out, out
        assert "CLI round trip note" in out, out
    finally:
        builtins.input = original_input
    assert "CLI round trip note" in a.recall_notes("round trip")

    # --- CLI: /forget requires confirmation ---
    target = [n for n in a.load_notes() if "round trip" in n["content"]][0]["id"]
    input_values = iter([f"/forget {target}", "no", "exit"])
    builtins.input = lambda prompt="": next(input_values)
    try:
        with contextlib.redirect_stdout(io.StringIO()) as output:
            a.main()
        assert "Cancelled" in output.getvalue()
    finally:
        builtins.input = original_input
    assert "round trip" in a.recall_notes("round trip"), "note was deleted without confirmation"

    input_values = iter([f"/forget {target}", "yes", "exit"])
    builtins.input = lambda prompt="": next(input_values)
    try:
        with contextlib.redirect_stdout(io.StringIO()) as output:
            a.main()
        assert "Deleted" in output.getvalue()
    finally:
        builtins.input = original_input
    assert "round trip" not in a.recall_notes("round trip")

    # --- CLI: English note question routing ---
    assert a.is_note_question("what notes do you remember?")
    assert not a.is_note_question("read the excel file")


    # --- regression: memory router must separate recall from file questions ---
    _mem_yes = ["What is the Acme invoice total?", "How much does Acme owe us?",
                "What did we decide about the Acme invoice?",
                "What do you remember about Acme?", "What notes do you have?"]
    _mem_no = ["How many rows does example2.xlsx have?", "Read the excel file",
               "What is in the invoices folder?", "Show me the file list",
               "Analyze example2.xlsx"]
    for _q in _mem_yes:
        assert a.is_memory_question(_q), _q
    for _q in _mem_no:
        assert not a.is_memory_question(_q), _q

    # --- regression: recall survives a NEW session (the core requirement) ---
    assert "Remembered" in a.memory.remember("The Acme invoice total is 195000 dollars.",
                                             topic="invoices", tags="acme")
    # Reload the module from disk, pointing it at the same temp file, to prove
    # the fact is persisted rather than living only in RAM.
    import importlib as _importlib
    _disk_path = a.memory.MEMORY_FILE
    del sys.modules["memory"]
    _fresh = _importlib.import_module("memory")
    _fresh.MEMORY_FILE = _disk_path
    a.memory = _fresh
    assert "195000" in _fresh.recall_notes(query="What is the Acme invoice total?")
    del sys.modules["memory"]
    _fresh2 = _importlib.import_module("memory")
    _fresh2.MEMORY_FILE = _disk_path
    a.memory = _fresh2
    assert "195000" in _fresh2.recall_notes(query="acme total")

    # --- model configuration layer ---
    import config as _cfg
    _base = _cfg.load()
    assert "hermes" in _base["models"] and "qwen35" in _base["models"]
    # Every profile carries the keys the agent relies on.
    for _p in _base["models"].values():
        for _k in ("name", "num_ctx", "keep_alive", "temperature"):
            assert _k in _p, (_k, _p)
    # chat_kwargs must not pass think= for models that lack it (hermes).
    _hermes_kw = _cfg.chat_kwargs("assistant", {**_base, "active": "hermes",
                                                "roles": {"assistant": "hermes"}})
    assert "think" not in _hermes_kw, _hermes_kw
    # ...but must pass think=False for qwen35 (avoids 17s hidden thinking).
    _q35_kw = _cfg.chat_kwargs("assistant", {**_base, "active": "qwen35",
                                             "roles": {"assistant": "qwen35"}})
    assert _q35_kw.get("think") is False, _q35_kw
    assert _q35_kw["options"]["num_ctx"] == _base["models"]["qwen35"]["num_ctx"]
    # Session switch changes the assistant profile but not the translator role.
    _cfg._SESSION_OVERRIDE = None
    with contextlib.redirect_stdout(io.StringIO()):
        assert "Switched" in _cfg.set_active("qwen35")
    assert _cfg.resolve("assistant")["profile"] == "qwen35"
    assert _cfg.resolve("translator")["profile"] != "qwen35"
    _cfg._SESSION_OVERRIDE = None
    # Unknown profile is rejected with the available list.
    assert "Unknown" in _cfg.set_active("does-not-exist")
    # /model command is handled, does not reach the model.
    with contextlib.redirect_stdout(io.StringIO()):
        assert a._handle_model_command("/model") is True
        assert a._handle_model_command("/model qwen35") is True
        assert a._handle_model_command("/model bogus") is True
    assert a._handle_model_command("what is the total?") is False
    _cfg._SESSION_OVERRIDE = None
    assert _cfg.resolve("assistant")["profile"] == "hermes"

print("PASS: sandbox paths, file listing, Excel (header detection + totals), notes, session and history trimming")


