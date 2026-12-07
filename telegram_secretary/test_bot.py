"""Offline smoke tests: no Telegram or Ollama access, no real notes or database touched."""
import os
import sys
import tempfile
import types
from pathlib import Path
sys.modules['ollama'] = types.SimpleNamespace(chat=lambda **kwargs: None)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import core
from bot import settings

with tempfile.TemporaryDirectory(prefix='secretary_test_', dir=tempfile.gettempdir()) as tmp:
    import agent_local
    agent_local.memory.MEMORY_FILE = Path(tmp) / 'memory.json'
    core.INFO = Path(tmp) / 'business_info.txt'
    core.INFO.write_text('نام شرکت: نمونه\nخدمات: چاپ', encoding='utf-8')
    conn = core.connect(Path(tmp) / 'test.sqlite3')
    sent = []
    send = lambda cid, text: sent.append((cid, text))
    def model(messages):
        assert 'خدمات: چاپ' in messages[0]['content']
        return 'ما خدمات چاپ ارائه می‌دهیم.'
    def admin_model(text, messages):
        raise AssertionError('Customer was allowed to call owner agent!')
    core.dispatch(conn,200,'مشتری','خدمات شما چیست؟',100,send,model,admin_model)
    assert any(cid==100 and '200' in text for cid,text in sent)
    assert any(cid==200 and 'چاپ' in text for cid,text in sent)
    assert not any('E:\\sherkat' in text for _,text in sent)
    sent.clear()
    core.dispatch(conn,100,'مدیر','/takeover 200',100,send,model,admin_model)
    core.dispatch(conn,200,'مشتری','سلام دوباره',100,send,lambda messages: (_ for _ in ()).throw(AssertionError('model should not run')),admin_model)
    assert any(cid==200 and 'منتظر' in text for cid,text in sent)
    core.dispatch(conn,100,'مدیر','/reply 200 سلام، پاسخ شما آماده است',100,send,model,admin_model)
    assert any(cid==200 and 'پاسخ مدیر' in text for cid,text in sent)
    core.dispatch(conn,100,'مدیر','/auto 200',100,send,model,admin_model)
    sent.clear()
    core.dispatch(conn,100,'مدیر','گزارش هفته را خلاصه کن',100,send,model,
                  lambda question, messages: 'پاسخ ایجنت مدیر')
    assert any(cid==100 and 'پاسخ ایجنت مدیر' in text for cid,text in sent)
    assert not any(cid==200 and 'پاسخ ایجنت مدیر' in text for cid,text in sent)
    sent.clear()
    core.dispatch(conn,200,'مشتری','example.xlsx را بخوان',100,send,lambda messages: 'اطلاعاتی ندارم؛ به مدیر ارجاع شد.',admin_model)
    assert any(cid==200 and 'اطلاعاتی ندارم' in text for cid,text in sent)
    assert conn.execute('SELECT COUNT(*) FROM history WHERE chat_id=200').fetchone()[0] > 1
    conn.commit()
    conn.close()
print('PASS: customer chat, admin notification, takeover, reply, auto, private-agent isolation, history')
