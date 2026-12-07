"""Customer-side flow, split into small steps.

register -> notify owner -> hand-off check -> (catalogue search) -> model reply.
Customers never reach file tools: the model is called without tools.
"""
from intents import customer_listing_query, wants_human
from prompts import (CATALOGUE_MARK, NO_MATCH_NOTE, customer_prompt)
from properties import NO_MATCH_MARK, search_properties

PLACEHOLDER = '[نام شرکت را وارد کنید]'
WELCOME = ('سلام! من دستیار خودکار شرکت هستم. پرسش خود را بفرستید؛ '
           'برای پاسخ انسانی موضوع را به مدیر ارجاع می‌دهم.')
TO_MANAGER = 'پیام شما به مدیر رسید؛ منتظر پاسخ ایشان باشید.'


def register(conn, chat_id, name, text) -> str:
    row = conn.execute('SELECT mode FROM clients WHERE chat_id=?', (chat_id,)).fetchone()
    mode = row[0] if row else 'auto'
    conn.execute('INSERT INTO clients(chat_id,name,mode,last_text) VALUES(?,?,?,?) '
                 'ON CONFLICT(chat_id) DO UPDATE SET name=excluded.name,last_text=excluded.last_text',
                 (chat_id, name[:100], mode, text[:500]))
    conn.commit()
    return mode


def notify_admin(send, admin_id, chat_id, name, text) -> bool:
    try:
        send(admin_id, f'پیام مشتری {name} ({chat_id}):\n{text[:2000]}')
        return True
    except Exception as exc:
        print(f'[admin notification failed] {exc}')
        send(chat_id, 'پیام شما ثبت شد، اما فعلاً ارسال اعلان به مدیر موفق نبود. '
                      'لطفاً بعداً دوباره تلاش کنید.')
        return False


def catalogue_context(text: str) -> str:
    """Deterministic search done by code, because small models skip tool calls."""
    try:
        filters = customer_listing_query(text)
        if filters is None:
            return ''
        result = search_properties(**filters)
        if not result or NO_MATCH_MARK in result:
            return NO_MATCH_NOTE
        return result
    except Exception as exc:
        print(f'[catalogue] {exc}')
        return ''


def answer(conn, chat_id, text, info_path, conversation, log, customer_turn, customer_answer):
    """Returns the reply text, or None when business info is not filled in."""
    info = info_path.read_text(encoding='utf-8-sig')[:6000]
    if PLACEHOLDER in info:
        return None
    system = customer_prompt(info)
    context = catalogue_context(text)
    # Result goes in the USER turn: small local models ignore facts in system messages.
    question = text + CATALOGUE_MARK + context if context else text
    reply = customer_turn(question, conversation(conn, chat_id, system), customer_answer)
    if not isinstance(reply, str) or not reply.strip():
        raise ValueError('Empty answer')
    return reply.strip()[:3500]


__all__ = ['register', 'notify_admin', 'answer', 'wants_human', 'WELCOME', 'TO_MANAGER']
