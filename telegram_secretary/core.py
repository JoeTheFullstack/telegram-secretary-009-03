"""Secretary core: database + thin router. No network needed for tests.

Business logic lives in small modules:
  intents.py         deterministic intent detection
  prompts.py         every model-facing prompt
  admin_commands.py  owner commands
  customer_flow.py   customer steps (register, notify, search, reply)
dispatch() only decides which of them to call.
"""
import sqlite3
from pathlib import Path

import admin_commands
import customer_flow
import system_info
from admin_commands import ADMIN_COMMANDS, ADMIN_HELP  # noqa: F401  (public names kept)
from intents import admin_listing_query, wants_human
from prompts import ADMIN_SYSTEM_PROMPT  # noqa: F401

BASE = Path(__file__).resolve().parent
DB = BASE / "secretary.sqlite3"
INFO = BASE / "business_info.txt"
HISTORY_KEEP_PER_CHAT = 200
PROCESSED_KEEP = 5000


# --------------------------------------------------------------------- storage
def connect(db=DB):
    connection = sqlite3.connect(db)
    connection.execute("CREATE TABLE IF NOT EXISTS clients (chat_id INTEGER PRIMARY KEY, name TEXT, mode TEXT NOT NULL DEFAULT 'auto', last_text TEXT DEFAULT '')")
    connection.execute("CREATE TABLE IF NOT EXISTS history (chat_id INTEGER NOT NULL, seq INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT NOT NULL, content TEXT NOT NULL)")
    connection.execute("CREATE TABLE IF NOT EXISTS processed_updates (update_id INTEGER PRIMARY KEY)")
    connection.commit()
    return connection


def conversation(conn, chat_id, system):
    rows = conn.execute("SELECT role, content FROM history WHERE chat_id=? ORDER BY seq DESC LIMIT 12", (chat_id,)).fetchall()
    return [{"role": "system", "content": system}] + [{"role": r, "content": c} for r, c in reversed(rows)]


def log(conn, chat_id, role, content):
    conn.execute("INSERT INTO history(chat_id,role,content) VALUES(?,?,?)", (chat_id, role, content))
    conn.commit()


def already_processed(conn, update_id: int) -> bool:
    return conn.execute("SELECT 1 FROM processed_updates WHERE update_id=?", (update_id,)).fetchone() is not None


def mark_processed(conn, update_id: int) -> None:
    conn.execute("INSERT OR IGNORE INTO processed_updates(update_id) VALUES(?)", (update_id,))
    conn.execute("DELETE FROM processed_updates WHERE update_id <= "
                 "(SELECT MAX(update_id) FROM processed_updates) - ?", (PROCESSED_KEEP,))
    conn.commit()


def prune_history(conn, keep_per_chat: int = HISTORY_KEEP_PER_CHAT) -> int:
    """Keep only the newest `keep_per_chat` messages of every chat."""
    cur = conn.execute(
        "DELETE FROM history WHERE seq IN ("
        " SELECT seq FROM ("
        "  SELECT seq, ROW_NUMBER() OVER (PARTITION BY chat_id ORDER BY seq DESC) AS n FROM history"
        " ) WHERE n > ?)", (keep_per_chat,))
    conn.commit()
    return cur.rowcount


# ----------------------------------------------------------------------- model
def customer_turn(question: str, messages: list, chat_fn):
    """One customer turn: plain chat, NO tools.

    Search is done deterministically before this call and its result is placed
    in `question`. Giving the model a search tool as well made it call the tool
    with empty arguments, overwrite the good result, and reply "nothing found".
    The customer path therefore stays tool-free.
    """
    convo = list(messages) + [{"role": "user", "content": question}]
    try:
        response = chat_fn(convo, None)
    except TypeError:
        response = chat_fn(convo)
    content = getattr(getattr(response, "message", response), "content", response)
    return (content or "").strip()


# ----------------------------------------------------------------------- admin
CATALOGUE_DATA_MARK = (
    "\n\n[دادهٔ فهرست املاک — پاسخ را فقط بر اساس همین بده؛ "
    "عدد، متراژ یا ملک تازه نساز. جمله‌ی کوتاه فارسی بنویس.]\n"
)


def _catalogue_answer(conn, chat_id, text, data, admin_answer):
    """Let the agent phrase the catalogue data; fall back to the raw rows.

    The owner asked for sentences, not a raw dump. The facts still come from the
    spreadsheet: the model only rewrites them, and if it fails the dump is used.
    """
    try:
        reply = admin_answer(text + CATALOGUE_DATA_MARK + data,
                             conversation(conn, chat_id, ADMIN_SYSTEM_PROMPT))
        if isinstance(reply, str) and reply.strip():
            return reply.strip()
    except Exception as exc:
        print(f'[catalogue phrasing] {exc}')
    return data


def _admin_turn(conn, chat_id, text, send, admin_answer):
    """Free text from the owner: explicit notes, memory, files, catalogue, else the agent."""
    from agent_local import explicit_note, remember, is_note_question, show_saved_notes
    from agent_local import is_memory_question, memory, run_tool
    note = explicit_note(text)
    if note is not None:
        answer = remember(note) if note else 'Note is empty. Use: /remember your note'
    elif text == '/notes':
        answer = memory.list_notes(limit=10)
    elif text.startswith('/search '):
        answer = memory.recall_notes(query=text[8:].strip())
    elif (file_call := system_info.file_read_request(text)) is not None:
        answer = run_tool(file_call["name"], file_call["args"])
    elif system_info.is_file_list_question(text):
        answer = run_tool('list_files', {})
    elif (system_answer := system_info.answer(text)) is not None:
        answer = system_answer
    elif (filters := admin_listing_query(text)) is not None:
        from properties import search_properties
        data = search_properties(**filters)
        answer = _catalogue_answer(conn, chat_id, text, data, admin_answer)
    elif is_note_question(text) or is_memory_question(text):
        recalled = memory.answer_from_memory(text)
        answer = recalled if recalled != 'No matching notes found.' else show_saved_notes()
    else:
        answer = admin_answer(text, conversation(conn, chat_id, ADMIN_SYSTEM_PROMPT))
    log(conn, chat_id, 'user', text)
    log(conn, chat_id, 'assistant', answer)
    send(chat_id, answer)


def _handle_admin(conn, chat_id, text, send, admin_answer):
    handler = admin_commands.find_handler(text)
    if handler:
        handler(conn, chat_id, text, send, log=log)
        return
    if text.startswith('/') and text.split()[0] not in ADMIN_COMMANDS:
        send(chat_id, 'Unknown command: ' + text.split()[0] + '\nSend /help to see the available commands.')
        return
    try:
        _admin_turn(conn, chat_id, text, send, admin_answer)
    except Exception as exc:
        message = str(exc) or type(exc).__name__
        print(f'[admin error] {message}')
        send(chat_id, 'Agent error: ' + message[:900])


# -------------------------------------------------------------------- customer
def _handle_customer(conn, chat_id, name, text, admin_id, send, customer_answer):
    if admin_id <= 0:
        send(chat_id, 'ربات هنوز توسط مدیر تنظیم نشده است. لطفاً بعداً مراجعه کنید.')
        return
    if text == '/start':
        send(chat_id, customer_flow.WELCOME)
        return
    mode = customer_flow.register(conn, chat_id, name, text)
    log(conn, chat_id, 'user', text)
    # The owner gets every customer message; owner can take over without exposing files.
    if not customer_flow.notify_admin(send, admin_id, chat_id, name, text):
        return
    if mode == 'manual' or wants_human(text):
        send(chat_id, customer_flow.TO_MANAGER)
        return
    if system_info.is_customer_probe(text):
        log(conn, chat_id, 'assistant', system_info.CUSTOMER_PROBE_REPLY)
        send(chat_id, system_info.CUSTOMER_PROBE_REPLY)
        return
    try:
        reply = customer_flow.answer(conn, chat_id, text, INFO, conversation, log,
                                     customer_turn, customer_answer)
        if reply is None:
            send(chat_id, 'پیام شما به مدیر رسید؛ اطلاعات کسب‌وکار هنوز تکمیل نشده است.')
            return
        log(conn, chat_id, 'assistant', reply)
        send(chat_id, reply)
    except Exception as exc:
        print(f'[customer model error] {exc}')
        send(chat_id, 'پیام شما به مدیر رسید؛ به‌زودی پاسخ می‌دهند.')


def dispatch(conn, chat_id, name, text, admin_id, send, customer_answer, admin_answer):
    """send(chat_id,text) and answer callbacks are injectable for offline tests."""
    text = text.strip()
    if not text:
        return
    if chat_id == admin_id:
        _handle_admin(conn, chat_id, text, send, admin_answer)
    else:
        _handle_customer(conn, chat_id, name, text, admin_id, send, customer_answer)
