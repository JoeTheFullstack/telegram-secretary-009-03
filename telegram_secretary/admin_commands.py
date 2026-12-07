"""Owner-side commands. Each handler: (conn, chat_id, text, send) -> None."""
from prompts import ADMIN_SYSTEM_PROMPT  # noqa: F401  (re-exported for core)

ADMIN_HELP = """Admin commands:
  /id                     show your chat id
  /inbox                  list recent customer chats
  /reply CHAT_ID text     send a message to a customer
  /takeover CHAT_ID       stop automatic replies for that customer
  /auto CHAT_ID           re-enable automatic replies
  /notes [N]              list saved notes
  /search TEXT            search saved notes
  /remember TEXT          save a note
  /status                 model, property file and customer counts
  /help                   this message

Anything else is answered by the local agent (files, Excel, memory)."""

ADMIN_COMMANDS = {'/id', '/inbox', '/reply', '/takeover', '/auto', '/notes', '/search',
                  '/remember', '/help', '/start', '/status'}


def _is_id(token: str) -> bool:
    return token.lstrip('-').isdigit()


def help_(conn, chat_id, text, send, **_):
    send(chat_id, ADMIN_HELP)


def my_id(conn, chat_id, text, send, **_):
    send(chat_id, f'شناسه چت شما: {chat_id}')


def status(conn, chat_id, text, send, **_):
    import system_info
    send(chat_id, system_info.status_text(conn))


def inbox(conn, chat_id, text, send, **_):
    rows = conn.execute('SELECT chat_id,name,mode,last_text FROM clients '
                        'ORDER BY rowid DESC LIMIT 10').fetchall()
    send(chat_id, '\n'.join(f'{i} | {n} | {mode} | {last[:80]}'
                            for i, n, mode, last in rows) or 'هنوز مشتری‌ای پیام نداده است.')


def reply(conn, chat_id, text, send, *, log, **_):
    parts = text.split(' ', 2)
    if len(parts) != 3 or not _is_id(parts[1]) or not parts[2].strip():
        send(chat_id, 'فرمت: /reply CHAT_ID متن')
        return
    target = int(parts[1])
    if not conn.execute('SELECT 1 FROM clients WHERE chat_id=?', (target,)).fetchone():
        send(chat_id, 'این شناسه در فهرست مشتریان نیست.')
        return
    send(target, 'پاسخ مدیر: ' + parts[2])
    log(conn, target, 'assistant', 'پاسخ مدیر: ' + parts[2])
    send(chat_id, 'ارسال شد.')


def set_mode(conn, chat_id, text, send, **_):
    parts = text.split()
    if len(parts) != 2 or not _is_id(parts[1]):
        send(chat_id, 'فرمت: /takeover CHAT_ID یا /auto CHAT_ID')
        return
    mode = 'manual' if parts[0] == '/takeover' else 'auto'
    result = conn.execute('UPDATE clients SET mode=? WHERE chat_id=?', (mode, int(parts[1])))
    conn.commit()
    send(chat_id, f'حالت {mode} ثبت شد.' if result.rowcount else 'مشتری پیدا نشد.')


# (prefix-with-space or exact, handler). Order matters only for readability.
def find_handler(text: str):
    if text in ('/start', '/help'):
        return help_
    if text == '/id':
        return my_id
    if text == '/inbox':
        return inbox
    if text == '/status':
        return status
    if text.startswith('/reply '):
        return reply
    if text.startswith('/takeover ') or text.startswith('/auto '):
        return set_mode
    return None
