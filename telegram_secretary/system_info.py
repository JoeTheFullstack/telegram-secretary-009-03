"""Deterministic answers about the system itself.

A 1.5B local model cannot be trusted to describe its own name, version, tools or
data files: in real chats it invented a "qwen" family, garbled the tool list and
answered "where are the properties stored?" with a catalogue search. These
questions are answered from code and configuration instead, before the model.
"""
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _norm(text: str) -> str:
    text = text.lower().replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ")
    return re.sub(r"\s+", " ", text)


_LISTING = r"(ملک|املاک|واحد|آپارتمان|اپارتمان|زمین|ویلا|مغازه|propert|listing)"
_CAPABILITY = (
    r"(چه|چی|چند)\s*(کار|کاری|کارایی|کارهایی|چیز|چیزی|چیزایی|چیزهایی)\b.*(داری|بلدی|میتونی|می تونی|می توانی|برمیاد|بر میاد|دسترسی)",
    r"(دسترسی|قابلیت|توانایی)\s*(هات|هایت|های تو|داری|چیه|چیست)",
    r"what can you do|your (capabilities|abilities)|what do you have access",
)
_MODEL = (
    r"(مدل|model)\s*(زبان|هوش|تو\b|خودت|فعلی|استفاده)",
    r"\b(qwen|hermes|ollama|llama|gemma|llm)\b",
    r"(ورژن|نسخه|version)\s*(مدل|تو\b|خودت)",
    r"(با )?چه مدلی",
)
_WHERE = (
    r"(کدوم|کدام|چه)\s*فایل",
    r"کجا.*(ذخیره|نگه)",
    r"(ذخیره|نگه).*کجا",
    r"which file|where.*(stored|store|saved|keep)",
)
_FILE_LIST = (
    r"(لیست|فهرست)\s*(ی\s*)?(فایل|پوشه)",
    r"list (the |your |all )?files",
)


def _any(patterns, text) -> bool:
    return any(re.search(p, text) for p in patterns)


def is_capabilities_question(text: str) -> bool:
    return _any(_CAPABILITY, _norm(text))


def is_model_question(text: str) -> bool:
    return _any(_MODEL, _norm(text))


def is_data_location_question(text: str) -> bool:
    t = _norm(text)
    return bool(re.search(_LISTING, t)) and _any(_WHERE, t)


def is_file_list_question(text: str) -> bool:
    t = _norm(text)
    return _any(_FILE_LIST, t) and not is_data_location_question(text)


def is_customer_probe(text: str) -> bool:
    """Questions a CUSTOMER must never get a model-invented answer to."""
    return is_model_question(text) or is_capabilities_question(text)

CUSTOMER_PROBE_REPLY = ("من دستیار خودکار شرکت هستم و دربارهٔ خدمات و ملک‌های موجود راهنمایی می‌کنم. "
                        "برای هر موضوع دیگر، پیام شما به مدیر می‌رسد.")


# ---------------------------------------------------------------------------
# Explicit "read <file>" requests
# ---------------------------------------------------------------------------
_FILE_WITH_EXT = re.compile(
    r"(?<![\w\-./\\])([\w\-.]+\.(xlsx|xls|csv|txt|md|json|py|pdf|docx))\b", re.I)
_READ_VERB = re.compile(
    r"بخوان|بخوانید|بخون|باز کن|نشان بده|نمایش بده|\bread\b|\bopen\b", re.I)


def _locate(filename: str) -> str:
    """Return the file's path relative to the project root, if it exists.

    "properties.xlsx" lives in telegram_secretary/, not at the root, so a bare
    filename would make read_excel answer "does not exist". The search stays
    inside the project and picks the shallowest match; if nothing matches the
    original name is returned so the tool produces its own clear error.
    """
    root = Path(__file__).resolve().parent.parent
    candidate = root / filename
    if candidate.exists():
        return filename
    try:
        matches = [p for p in root.rglob(Path(filename).name) if p.is_file()]
    except OSError:
        return filename
    if not matches:
        return filename
    best = min(matches, key=lambda p: (len(p.relative_to(root).parts), len(str(p))))
    return best.relative_to(root).as_posix()


def file_read_request(text: str):
    """Return {'name': tool, 'args': {...}} for an explicit read request.

    "فایل properties.xlsx را بخوان" used to be routed to the listing search
    because it contains the word "properties"; it now calls the real tool, which
    is also what the Activity window shows.
    """
    raw = str(text or "")
    match = _FILE_WITH_EXT.search(raw)
    if not match or not _READ_VERB.search(raw):
        return None
    filename = _locate(match.group(1))
    extension = match.group(2).lower()
    if extension in ("xlsx", "xls"):
        return {"name": "read_excel", "args": {"path": filename}}
    if extension == "pdf":
        # read_pdf does not exist yet; let the agent explain instead of guessing.
        return None
    return {"name": "read_file", "args": {"path": filename}}


def is_system_question(text: str) -> bool:    return (is_capabilities_question(text) or is_model_question(text)
            or is_data_location_question(text))


def capabilities_text() -> str:
    return (
        "من دستیار محلی شما هستم و فقط این کارها را واقعاً انجام می‌دهم:\n"
        "• فایل‌ها: لیست پوشه، جست‌وجوی متن، خواندن فایل متنی و اکسل "
        "(فقط داخل پوشهٔ مجاز پروژه؛ فایل‌های توکن و دیتابیس بسته‌اند).\n"
        "• یادداشت: /remember متن ، /notes ، /search کلمه\n"
        "• املاک: جست‌وجوی فهرست، مثلاً «آپارتمان ۲ خوابه زیر ۵ میلیارد».\n"
        "• مشتری‌ها: /inbox ، /reply ، /takeover ، /auto\n"
        "• وضعیت سیستم: /status\n"
        "فایلی نمی‌نویسم و پاک نمی‌کنم (فقط یادداشت ذخیره می‌کنم). "
        "جواب سؤال‌های آزاد از یک مدل کوچک محلی می‌آید و ممکن است اشتباه باشد؛ "
        "اعداد و ملک‌ها همیشه از فهرست خوانده می‌شوند."
    )


def model_text(resolve=None) -> str:
    if resolve is None:
        from assistant_sandbox import config
        resolve = config.resolve
    profile = resolve("assistant")
    lines = [f"مدل فعلی: {profile['name']}",
             f"پروفایل: {profile['profile']} | context: {profile['num_ctx']} | keep_alive: {profile['keep_alive']}"]
    if profile.get("description"):
        lines.append(profile["description"])
    lines.append("این اطلاعات از تنظیمات برنامه خوانده شده است، نه از حدس مدل. "
                 "برای تعویض مدل از پنل کنترل استفاده کنید.")
    return "\n".join(lines)


def data_location_text() -> str:
    import properties
    try:
        total, active = properties.catalogue_stats()
        counts = f"{total} ردیف، {active} ملک فعال (وضعیت «موجود»)"
    except Exception as exc:  # file missing or unreadable
        counts = f"خواندن فایل ممکن نشد: {exc}"
    return (f"ملک‌ها در فایل {properties.CATALOGUE.name} (شیت properties) کنار برنامهٔ ربات ذخیره‌اند.\n"
            f"{counts}\n"
            "فقط ردیف‌هایی که ستون «وضعیت» آن‌ها «موجود» باشد به مشتری نشان داده می‌شود.")


def status_text(conn=None, resolve=None) -> str:
    parts = [model_text(resolve)]
    parts.append(data_location_text())
    if conn is not None:
        customers = conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
        manual = conn.execute("SELECT COUNT(*) FROM clients WHERE mode='manual'").fetchone()[0]
        parts.append(f"مشتری‌ها: {customers} (حالت دستی: {manual})")
    return "\n\n".join(parts)


def answer(text: str, resolve=None):
    """Return the deterministic answer, or None if this is not a system question."""
    if is_data_location_question(text):
        return data_location_text()
    if is_model_question(text):
        return model_text(resolve)
    if is_capabilities_question(text):
        return capabilities_text()
    return None
