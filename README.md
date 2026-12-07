# منشی هوشمند محلی — دستیار فایل + ربات تلگرام املاک

دستیار محلی روی همین کامپیوتر (بدون API ابری) که:
فایل‌ها را می‌خواند، در تلگرام به‌عنوان منشی املاک به مشتری جواب می‌دهد، و همه‌ی
قیمت/متراژ/امکانات را فقط از فهرست املاک می‌خواند — نه از حافظه‌ی مدل.

---

## ساختار

```
sherkat2/
├─ assistant_sandbox/        مغز مشترک (ابزارها، حافظه، تنظیمات مدل)
│  ├─ assistant.py           ۸ ابزار فایل + حافظه + CLI
│  ├─ memory.py              حافظه‌ی بلندمدت ساختاریافته
│  ├─ config.py              پروفایل مدل‌ها (تنها منبع نام مدل)
│  ├─ netenv.py              NO_PROXY برای localhost (رفع خطای 503)
│  ├─ activity.py            لاگ JSONL فراخوانی ابزارها
│  └─ test_assistant.py      تست آفلاین
├─ telegram_secretary/       ربات تلگرام و پنل
│  ├─ bot.py                 long polling + جلوگیری از پیام تکراری
│  ├─ core.py                مسیریاب نازک (فقط dispatch)
│  ├─ customer_flow.py       مسیر مشتری (بدون ابزار)
│  ├─ admin_commands.py      دستورهای مدیر
│  ├─ intents.py             تشخیص قطعی «سؤال ملکی»
│  ├─ prompts.py             پرامپت‌های مدل
│  ├─ system_info.py         جواب قطعی /status و سؤال‌های سیستمی
│  ├─ properties.py          جست‌وجوی امن فهرست املاک
│  ├─ properties.xlsx        فهرست املاک (شیت properties + راهنما)
│  ├─ supervisor.py          مدیریت پروسه‌ی ربات + چرخه‌ی مدل Ollama
│  ├─ panel.py               پنل کنترل Tkinter
│  ├─ test_*.py              تست‌های آفلاین
│  └─ config.env             توکن (gitignore) — از config.example.env بسازید
├─ tools/
│  ├─ activity_window.py     پنجرهٔ «فعالیت ابزارها و فایل‌ها»
│  └─ backup_project.py      بکاپ ZIP قابل انتقال
└─ logs/tool_events.jsonl    لاگ فراخوانی ابزارها (gitignore)
```

---

## پیش‌نیاز

- **Python 3.15** با `tkinter` (روی ویندوز همراه خود Python نصب می‌شود).
- **Ollama** نصب و در حال اجرا روی `127.0.0.1:11434` با مدل‌های موجود.
- وابستگی‌ها: `pip install -r requirements.txt`

بررسی سریع:

```powershell
python --version
ollama list
```

---

## نصب و تنظیم

```powershell
cd "E:\sherkat2_portable_fixed-4 ChatGPT+claude patch\sherkat2"
pip install -r requirements.txt
Copy-Item telegram_secretary\config.example.env telegram_secretary\config.env
notepad telegram_secretary\config.env     # توکن و ADMIN_CHAT_ID
```

`config.env` سه کلید دارد: `TELEGRAM_BOT_TOKEN`، `ADMIN_CHAT_ID`، `OLLAMA_MODEL`
(خالی بگذارید تا پروفایل `assistant_sandbox/config.json` استفاده شود).

اگر فایل‌های شرکت جایی بیرون از پوشهٔ پروژه‌اند، `SHERKAT_DATA_DIR` را ست کنید:

```powershell
$env:SHERKAT_DATA_DIR = "D:\company-data"
```

---

## اجرا

| کار | دستور |
|---|---|
| پنل کنترل (توصیه‌شده) | `python telegram_secretary\panel.py` |
| دستیار خط فرمان | `python assistant_sandbox\assistant.py` |
| پنجرهٔ فعالیت ابزارها | `python tools\activity_window.py` |
| بکاپ ZIP | `python tools\backup_project.py` |

پنل: **Start** (اول Ollama و مدل را چک می‌کند)، **Stop**، **Test model**،
**Unload model**، و **Save and restart**.

---

## فهرست املاک

`telegram_secretary/properties.xlsx` → شیت `properties`.
شیت `راهنما` معنی هر ستون را دارد. قاعده‌ها:

- فقط ردیف‌هایی که `وضعیت` آن‌ها **موجود** یا **رزرو** است به مشتری نشان داده می‌شوند.
  `فروخته` / `ناموجود` / `اجاره رفته` / `نمونه` نادیده گرفته می‌شوند.
- `خواب` تعداد اتاق خواب است، `اتاق` تعداد کل اتاق‌ها. برای ملک تجاری
  `خواب` را **خالی** بگذارید (نه صفر).
- `آدرس` به مشتری نشان داده نمی‌شود مگر مدیر صریحاً بخواهد.
- سرسطرها و ترتیب ستون‌ها را عوض نکنید؛ ربات بر اساس همین نام‌ها می‌خواند.

---

## مدل‌ها و Ollama

- نام مدل فقط از `config.env` یا `assistant_sandbox/config.json` خوانده می‌شود؛
  هیچ نامی در کد hard-code نشده است.
- **Stop** ربات را می‌بندد ولی **مدل را تخلیه نمی‌کند**.
- تخلیه با دکمهٔ **Unload model** انجام می‌شود: `ollama stop MODEL` و اگر CLI
  نبود، `keep_alive=0` روی API؛ سپس با `/api/ps` تأیید و RAM/VRAM گزارش می‌شود.
- **Save and restart** وقتی مدل عوض شود: توقف ربات → تخلیهٔ مدل قبلی →
  تأیید با `ollama ps` → گزارش حافظه → لود مدل جدید → ذخیرهٔ تنظیمات → اجرای ربات.
- GPU این سیستم ۲ گیگابایت است (`MX330`): مدل‌های ۲٫۵+ گیگی کامل روی GPU جا
  نمی‌شوند و ممکن است 503 بدهند.

---

## تست‌ها

همه آفلاین‌اند: نه تلگرام، نه Ollama واقعی، و هیچ فایلی در پوشهٔ پروژه نمی‌سازند.

```powershell
cd telegram_secretary
python test_bot.py
python test_architecture.py
python test_portability.py
python test_properties.py

cd ..\assistant_sandbox
python test_assistant.py
```

چک‌لیست تست‌های زنده/دستی: `PORTABLE_TEST_CHECKLIST.md`.

---

## بکاپ، انتقال، بازیابی

**بکاپ:** `python tools\backup_project.py` یک ZIP در `backups/` می‌سازد
(بدون `config.env` و بدون لاگ‌ها؛ SQLite با backup API کپی می‌شود).
بکاپ‌های دستی این پروژه در `backups\pre_rasht_*` و `backups\pre_reset_*` هستند.

**انتقال به کامپیوتر دیگر:**

1. کل پوشه را کپی کنید (یا ZIP بکاپ را باز کنید).
2. `pip install -r requirements.txt`
3. Ollama را نصب و مدل‌ها را از قبل موجود کنید (`ollama list`).
4. `config.example.env` → `config.env` و توکن را **در همان کامپیوتر** وارد کنید.
5. تست‌های آفلاین را اجرا کنید، بعد پنل.

**بازیابی:** ZIP بکاپ را در مسیر دلخواه باز کنید؛ `config.env` را جدا بسازید.
پوشهٔ `backups\pre_reset_*` شامل دیتابیس/حافظهٔ قبل از پاک‌سازی است.

---

## امنیت

- همهٔ مسیرهای ابزار داخل `SHERKAT_DATA_DIR` (پیش‌فرض: پوشهٔ پروژه) قفل‌اند؛
  `config.env`، `*.sqlite3`، `*.pem`، `*.key` از ابزارها مسدودند.
- مشتری به هیچ ابزاری دسترسی ندارد؛ جست‌وجوی ملک پیش از مدل و قطعی انجام می‌شود.
- `config.env` در `.gitignore` است. اگر توکن لو رفت، در BotFather دستور `/revoke`.

---

## Git

```powershell
git remote -v
git push -u origin main
```

`.gitignore` توکن، دیتابیس، حافظه، لاگ‌ها و بکاپ‌ها را کنار می‌گذارد.
