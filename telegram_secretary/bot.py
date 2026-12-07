"""Telegram long-polling runner. Standard library HTTP; ollama Python package required."""
import json
import time
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from core import already_processed, connect, dispatch, mark_processed, prune_history

BASE = Path(__file__).resolve().parent

# Localhost must never go through a system proxy (VPN tools break Ollama this way).
PROJECT_ROOT = BASE.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from assistant_sandbox import netenv  # noqa: E402,F401


def settings():
    path = BASE / 'config.env'
    if not path.exists():
        raise RuntimeError('config.env پیدا نشد؛ config.example.env را کپی و تکمیل کنید.')
    config = {}
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        if line.strip() and not line.lstrip().startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            config[key.strip()] = value.strip().strip('"')
    token = config.get('TELEGRAM_BOT_TOKEN', '')
    if not token or token == 'PASTE_BOTFATHER_TOKEN_HERE' or ':' not in token:
        raise RuntimeError('TELEGRAM_BOT_TOKEN را در config.env وارد کنید.')
    try:
        admin = int(config.get('ADMIN_CHAT_ID', '0'))
    except ValueError as exc:
        raise RuntimeError('ADMIN_CHAT_ID باید یک عدد باشد.') from exc
    # OLLAMA_MODEL in config.env overrides the shared config.py profile.
    return token, admin, config.get('OLLAMA_MODEL', '').strip()


def api(token, method, data=None, timeout=45):
    url = 'https://api.telegram.org/bot' + token + '/' + method
    body = urllib.parse.urlencode(data or {}).encode('utf-8') if data is not None else None
    req = urllib.request.Request(url, data=body)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        result = json.load(response)
    if not result.get('ok'):
        raise RuntimeError(method + ' failed: ' + str(result.get('description', 'unknown')))
    return result['result']


def send(token, chat_id, text):
    text = str(text).strip() or '(بدون متن)'
    for i in range(0, len(text), 3500):
        api(token, 'sendMessage', {'chat_id': chat_id, 'text': text[i:i+3500]}, timeout=15)


def main():
    token, admin, env_model = settings()
    # Import only after config validation, for clearer errors when first installing.
    from ollama import chat
    import agent_local as agent
    # Agent config (model, num_ctx, keep_alive, thinking) lives in config.py so the
    # CLI and the bot share one source of truth. config.env may still pin a model.
    if env_model:
        # A model pinned in config.env becomes an in-process profile. Only do this
        # when the value is non-empty, otherwise the profile name would be "_env"
        # with an empty model name.
        agent.config.add_runtime_profile("_env", env_model)
        agent.config.set_active("_env")
    else:
        print('using profile from assistant_sandbox/config.json')
    assistant_profile = agent.config.resolve("assistant")
    model = assistant_profile["name"]
    agent.MODEL = model
    print(f'agent profile: {assistant_profile["profile"]} '
          f'(ctx={assistant_profile["num_ctx"]}, keep_alive={assistant_profile["keep_alive"]})')
    if len(sys.argv) == 2 and sys.argv[1] == '--remove-webhook':
        api(token, 'deleteWebhook', {'drop_pending_updates': 'false'})
        print('Webhook disabled. Start the bot normally for long polling.')
        return
    webhook = api(token, 'getWebhookInfo')
    if webhook.get('url'):
        raise RuntimeError('This bot already has a webhook. Stopped without changing it. If you intend to switch to polling, run: python bot.py --remove-webhook')
    conn = connect()
    pruned = prune_history(conn)
    if pruned:
        print(f'pruned {pruned} old history rows')
    me = api(token, 'getMe')
    print(f'Connected to @{me["username"]} | model={model} | admin={admin or "unset"}')
    if not admin:
        print('ADMIN_CHAT_ID=0: send /id from your private Telegram chat; customers are disabled until you set admin ID and restart.')
    offset = None
    while True:
        try:
            updates = api(token, 'getUpdates', {'offset': offset or 0, 'timeout': 25, 'allowed_updates': '["message"]'}, timeout=35)
            for update in updates:
                offset = update['update_id'] + 1
                if already_processed(conn, update['update_id']):
                    continue
                msg = update.get('message', {})
                chat_info = msg.get('chat', {})
                if chat_info.get('type') != 'private' or not isinstance(msg.get('text'), str):
                    continue
                chat_id = chat_info['id']
                who = msg.get('from', {})
                name = (who.get('first_name', '') + ' ' + who.get('last_name', '')).strip() or who.get('username','مشتری')
                text = msg['text']
                if text.startswith('/id') and admin == 0:
                    send(token,chat_id,f'شناسه چت شما: {chat_id}\nاین عدد را در ADMIN_CHAT_ID قرار دهید و برنامه را دوباره اجرا کنید.')
                    continue
                # Do not let a customer use internal commands or see the local agent.
                dispatch(conn,chat_id,name,text,admin,
                         lambda cid, msg: send(token,cid,msg),
                         lambda messages, tools=None: chat(
                             messages=messages,
                             tools=tools or None,
                             **agent.config.chat_kwargs('assistant')),

                         lambda question, messages: agent.run_turn(messages + [{'role':'user','content':question}]))
                mark_processed(conn, update['update_id'])
        except KeyboardInterrupt:
            print('\nStopped.'); break
        except (urllib.error.URLError, TimeoutError, RuntimeError, ValueError) as exc:
            print(f'[polling] {str(exc).replace(token, '[REDACTED]')}')
            time.sleep(5)

if __name__ == '__main__':
    main()
