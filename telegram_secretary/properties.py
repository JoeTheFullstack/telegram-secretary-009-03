r"""Property catalogue: a small, SAFE search tool for customer-facing chat.

Security model (important):
  * Only ONE file is ever read: properties.xlsx next to this module.
  * No path argument is accepted from the model, so it cannot reach other files.
  * Returns at most MAX_RESULTS compact rows.
  * Prices are only reported when the file has them; nothing is invented.
  * The exact address is hidden unless the caller explicitly asks for it.

Sheet layout: the "properties" sheet holds the data; a "راهنما" guide sheet may
sit beside it. Rows whose status is فروخته / ناموجود / نمونه / اجاره رفته are
never returned, so sample rows can stay in the file without reaching customers.
"""
from pathlib import Path

BASE = Path(__file__).resolve().parent
CATALOGUE = BASE / "properties.xlsx"

DATA_SHEET = "properties"
MAX_RESULTS = 6
MAX_CHARS = 2500
# Stable marker found in every "nothing matched" reply (callers test for it).
NO_MATCH_MARK = "ملک مطابقی پیدا نشد"

# Column names expected in the spreadsheet (Persian or English accepted).
COL_ALIASES = {
    "code":        ["کد", "code", "id", "کد ملک"],
    "city":        ["شهر", "city", "town"],
    "type":        ["نوع", "type", "kind", "نوع ملک"],
    "deal":        ["معامله", "deal", "transaction", "نوع معامله"],
    "area":        ["منطقه", "area", "district", "region", "محله"],
    "address":     ["آدرس", "address", "نشانی"],
    "size":        ["متراژ", "size", "sqm", "متر", "متراژ (متر)"],
    "rooms":       ["اتاق", "rooms", "room", "تعداد اتاق"],
    "bedrooms":    ["خواب", "bedrooms", "bedroom", "خوابه", "اتاق خواب"],
    "floor":       ["طبقه", "floor"],
    "year_built":  ["سال ساخت", "year_built", "year", "سال"],
    "parking":     ["پارکینگ", "parking", "parks"],
    "deed":        ["سند", "deed", "document", "نوع سند"],
    "price":       ["قیمت", "price", "amount", "قیمت کل"],
    "price_per_m": ["قیمت هر متر", "price_per_m", "price per metre", "price per meter"],
    "rent":        ["اجاره ماهیانه", "اجاره", "rent", "monthly_rent"],
    "status":      ["وضعیت", "status"],
    "notes":       ["توضیحات", "notes", "description", "desc"],
}

# Statuses that must never be offered to a customer.
EXCLUDED_STATUSES = {
    "فروخته", "فروخته شد", "ناموجود", "نمونه", "اجاره رفته", "حذف شده",
    "sold", "unavailable", "sample", "deleted", "rented",
}

NO_PARKING = {"", "ندارد", "no", "0", "بدون پارکینگ", "-"}


def _sheets():
    """Return the data frame from the "properties" sheet (else the first)."""
    import pandas as pd
    book = pd.read_excel(CATALOGUE, dtype=str, sheet_name=None)
    if not book:
        return None
    for name, frame in book.items():
        if str(name).strip().lower() == DATA_SHEET:
            return frame
    return next(iter(book.values()))


def _load():
    """Read the catalogue into a list of dicts with normalised keys."""
    if not CATALOGUE.exists():
        raise FileNotFoundError(f"Catalogue not found: {CATALOGUE.name}")
    import pandas as pd
    df = _sheets()
    if df is None:
        return []
    df = df.dropna(how="all")
    mapping = {}
    for key, aliases in COL_ALIASES.items():
        wanted = [a.strip().lower() for a in aliases]
        for col in df.columns:
            if str(col).strip().lower() in wanted:
                mapping[key] = col
                break
    rows = []
    for _, row in df.iterrows():
        item = {}
        for key, col in mapping.items():
            value = row.get(col)
            item[key] = "" if pd.isna(value) else str(value).strip()
        if item.get("code") or item.get("type"):
            rows.append(item)
    return rows


def _digits(text: str) -> str:
    """Convert Persian/Arabic digits to ASCII and strip thousands separators.

    The Persian decimal mark U+066B (٫) becomes "." so that "۴٫۵ میلیارد"
    is read as 4.5 rather than 45.
    """
    table = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    cleaned = str(text).translate(table)
    cleaned = cleaned.replace("٫", ".")
    for ch in (",", "٬", " ", "\u200c"):
        cleaned = cleaned.replace(ch, "")
    return cleaned


def _number(value):
    """Parse a number such as '4500000000', '۴٫۵ میلیارد', '5B' or '2.5 billion'."""
    import re
    text = _digits(value).lower().replace(" ", "")

    # English shorthand: 5b / 5bn / 5 billion / 800m / 800 million
    m = re.search(r"(\d+(?:\.\d+)?)\s*(billion|bil|bn|b|million|mil|mn|m|k)\b", text)
    if m:
        amount = float(m.group(1))
        unit = m.group(2)
        factor = {"billion": 1e9, "bil": 1e9, "bn": 1e9, "b": 1e9,
                  "million": 1e6, "mil": 1e6, "mn": 1e6, "m": 1e6,
                  "k": 1e3}[unit]
        return amount * factor

    multiplier = 1
    if "میلیارد" in text:
        multiplier = 1_000_000_000
    elif "میلیون" in text:
        multiplier = 1_000_000
    digits = "".join(ch for ch in text.split("میلیارد")[0].split("میلیون")[0]
                     if ch.isdigit() or ch == ".")
    if not digits:
        return None
    try:
        return float(digits) * multiplier
    except ValueError:
        return None


def _money(value):
    """Render a stored price as '4,500,000,000'; empty when unparseable."""
    number = _number(value)
    if number is None:
        return str(value or "").strip()
    return f"{int(number):,}"


def catalogue_stats():
    """(total rows, rows that may be offered). Used to explain empty results."""
    rows = _load()
    return len(rows), sum(1 for r in rows if _is_available(r))


def _no_match_message(rows) -> str:
    total = len(rows)
    active = sum(1 for r in rows if _is_available(r))
    if active == 0:
        return (f"{NO_MATCH_MARK}: در فهرست هیچ ملک فعالی نیست "
                f"({total} ردیف با وضعیت نمونه/فروخته‌شده/ناموجود نادیده گرفته می‌شود). "
                "برای فعال‌شدن یک ملک، ستون «وضعیت» آن را «موجود» کنید.")
    return (f"{NO_MATCH_MARK}: با این فیلترها موردی نیست؛ "
            f"{active} ملک فعال دیگر در فهرست هست.")


def _status_of(item):
    return item.get("status", "").strip().lower().replace("ي", "ی").replace("ك", "ک")


def _is_available(item):
    return _status_of(item) not in EXCLUDED_STATUSES


def _has_parking(item):
    return item.get("parking", "").strip().lower() not in NO_PARKING


def search_properties(query: str = "", property_type: str = "", area: str = "",
                      min_bedrooms: int = 0, max_price: float = 0,
                      limit: int = MAX_RESULTS, deal: str = "",
                      min_size: float = 0, max_size: float = 0,
                      require_parking: bool = False, min_year: int = 0,
                      include_address: bool = False, city: str = "",
                      min_rooms: int = 0, rooms: int = 0, sort: str = "") -> str:
    """Search the property catalogue and return matching listings.

    Args:
        query: Free text; matched against every column of the row.
        property_type: e.g. "آپارتمان" or "زمین". Empty means any.
        area: District name, e.g. "گلسار". Empty means any.
        min_bedrooms: Minimum number of bedrooms (0 = no filter). A listing with
            an empty bedrooms cell (commercial units) never matches this.
        max_price: Maximum price in the catalogue's unit (0 = no limit).
        limit: Maximum rows to return (1-10).
        deal: "فروش" or "اجاره". Empty means any.
        min_size: Minimum floor area in square metres (0 = no filter).
        max_size: Maximum floor area in square metres (0 = no filter).
        require_parking: Only rows that have a parking space.
        min_year: Minimum build year, e.g. 1398 (0 = no filter).
        include_address: Include the exact address. Off by default: a customer
            should not receive a street address before the manager approves.
        city: City name, e.g. "رشت". Empty means any.
        min_rooms: Minimum total rooms (اتاق), independent of bedrooms.
        rooms: EXACT number of total rooms ("۲ اتاقه" = rooms of exactly 2).
        sort: "price_desc" / "price_asc" / "size_desc" / "size_asc", or "".
    """
    try:
        rows = _load()
    except FileNotFoundError:
        return "No property catalogue is available yet."
    except Exception as exc:
        return f"Error reading the catalogue: {exc}"

    text = (query or "").strip().lower()
    want_type = (property_type or "").strip().lower()
    want_area = (area or "").strip().lower()
    want_deal = (deal or "").strip().lower()
    want_city = (city or "").strip().lower()
    try:
        want_bed = int(min_bedrooms or 0)
    except (TypeError, ValueError):
        want_bed = 0
    try:
        want_rooms = int(min_rooms or 0)
    except (TypeError, ValueError):
        want_rooms = 0
    try:
        exact_rooms = int(rooms or 0)
    except (TypeError, ValueError):
        exact_rooms = 0
    try:
        cap = float(max_price or 0)
    except (TypeError, ValueError):
        cap = 0.0
    try:
        floor_min = float(min_size or 0)
        floor_max = float(max_size or 0)
    except (TypeError, ValueError):
        floor_min = floor_max = 0.0
    try:
        year_min = int(min_year or 0)
    except (TypeError, ValueError):
        year_min = 0

    matches = []
    for item in rows:
        if not _is_available(item):
            continue
        haystack = " ".join(item.values()).lower()
        if want_type and want_type not in haystack:
            continue
        if want_area and want_area not in haystack:
            continue
        if want_city and want_city not in item.get("city", "").lower():
            continue
        if want_deal:
            row_deal = item.get("deal", "").lower()
            if not row_deal or not (want_deal in row_deal or row_deal in want_deal):
                continue
        if text:
            # Every meaningful word of the query should appear somewhere.
            words = [w for w in text.replace("؟", " ").split() if len(w) > 1]
            if words and not all(w in haystack for w in words):
                continue
        if want_bed:
            beds = _number(item.get("bedrooms", ""))
            if beds is None or beds < want_bed:
                continue
        if want_rooms:
            rooms_value = _number(item.get("rooms", ""))
            if rooms_value is None or rooms_value < want_rooms:
                continue
        if exact_rooms:
            # "۲ اتاقه" must mean exactly two rooms, and a unit whose rooms cell
            # is empty must never match. Bedrooms are a different column.
            rooms_value = _number(item.get("rooms", ""))
            if rooms_value is None or rooms_value != exact_rooms:
                continue
        if cap:
            price = _number(item.get("price", ""))
            if price is None or price > cap:
                continue
        if floor_min or floor_max:
            size = _number(item.get("size", ""))
            if size is None:
                continue
            if floor_min and size < floor_min:
                continue
            if floor_max and size > floor_max:
                continue
        if require_parking and not _has_parking(item):
            continue
        if year_min:
            year = _number(item.get("year_built", ""))
            if year is None or year < year_min:
                continue
        matches.append(item)

    if sort and matches:
        field, reverse = {
            "price_desc": ("price", True), "price_asc": ("price", False),
            "size_desc": ("size", True), "size_asc": ("size", False),
        }.get(sort, ("", False))
        if field:
            def _sort_key(item):
                value = _number(item.get(field, ""))
                return float("-inf") if value is None else value

            matches.sort(key=_sort_key, reverse=reverse)

    if not matches:
        return _no_match_message(rows)

    count = max(1, min(int(limit or MAX_RESULTS), 10))
    lines = []
    for item in matches[:count]:
        parts = []
        for label, key in (("کد", "code"), ("شهر", "city"), ("نوع", "type"),
                           ("معامله", "deal"), ("منطقه", "area")):
            if item.get(key):
                parts.append(f"{label}: {item[key]}")
        if include_address and item.get("address"):
            parts.append(f"آدرس: {item['address']}")
        for label, key in (("متراژ", "size"), ("اتاق", "rooms"), ("خواب", "bedrooms"),
                           ("طبقه", "floor"), ("سال ساخت", "year_built"),
                           ("پارکینگ", "parking"), ("سند", "deed")):
            if item.get(key):
                parts.append(f"{label}: {item[key]}")
        if item.get("price"):
            parts.append(f"قیمت: {_money(item['price'])}")
        if item.get("price_per_m"):
            parts.append(f"قیمت هر متر: {_money(item['price_per_m'])}")
        if item.get("rent"):
            parts.append(f"اجاره ماهیانه: {_money(item['rent'])}")
        if item.get("status"):
            parts.append(f"وضعیت: {item['status']}")
        if item.get("notes"):
            parts.append(f"توضیحات: {item['notes']}")
        lines.append(" | ".join(parts))

    header = f"{len(matches)} مورد پیدا شد" + (f" (نمایش {len(lines)})" if len(matches) > len(lines) else "")
    return header + "\n" + "\n".join(lines)[:MAX_CHARS]


def parse_natural(text: str) -> dict:
    """Extract search filters from a free-form sentence.

    "آپارتمان ۲ خوابه در امام علی زیر ۵ میلیارد"
      -> {"property_type": "آپارتمان", "min_bedrooms": 2,
          "area": "امام علی", "max_price": 5000000000}

    Only keys accepted by search_properties() are ever returned.
    """
    import re
    raw = str(text or "")
    norm = _digits(raw).lower()
    lowered = raw.lower()
    filters = {}

    # English words map onto the Persian values used in the catalogue.
    english_types = {
        "apartment": "آپارتمان", "flat": "آپارتمان", "house": "آپارتمان",
        "home": "آپارتمان", "land": "زمین", "plot": "زمین", "villa": "ویلا",
        "shop": "مغازه", "store": "مغازه", "office": "اداری", "garden": "باغ",
        "commercial": "تجاری", "clinic": "تجاری",
    }
    matched = False
    for word, persian in english_types.items():
        if re.search(r"\b" + word + r"\b", lowered):
            filters["property_type"] = persian
            matched = True
            break
    if not matched:
        for word in ("آپارتمان", "اپارتمان", "زمین", "ویلا", "مغازه", "مستغلات",
                     "تجاری", "کلینیک", "مطب", "اداری", "باغ"):
            if word in raw:
                filters["property_type"] = word
                break

    # sale vs rent. Persian verb forms are included ("بخرم", "بفروش") because a
    # customer rarely types the noun. Rent wins only when no sale word appears.
    SALE = r"خرید|خرم|بخرم|بخر|خریدن|فروش|بفروش|buy|purchase|sale|for sale"
    RENT = r"اجاره|رهن|کرایه|rent|lease|tenan"
    if re.search(RENT, lowered) and not re.search(SALE, lowered):
        filters["deal"] = "اجاره"
    elif re.search(SALE, lowered):
        filters["deal"] = "فروش"

    # bedrooms: "۲ خوابه" / "2 خواب" / "دوخوابه"
    m = re.search(r"(\d+)\s*خواب", norm)
    if m:
        filters["min_bedrooms"] = int(m.group(1))
    else:
        m = re.search(r"(\d+)\s*(?:bed(?:room)?s?)", lowered)
        if m:
            filters["min_bedrooms"] = int(m.group(1))
    if "min_bedrooms" not in filters:
        words = {"یک": 1, "دو": 2, "سه": 3, "چهار": 4, "پنج": 5}
        for w, n in words.items():
            if re.search(w + r"\s*خواب", raw):
                filters["min_bedrooms"] = n
                break

    # total rooms ("اتاق"), never confused with bedrooms ("خواب").
    # "۲ اتاقه" means exactly 2 rooms; "حداقل ۲ اتاق" means at least 2.
    m = re.search(r"(?:حداقل|دست‌کم|بالای|بیشتر از|from)\s*(\d+)\s*اتاق(?!\s*خواب)", norm)
    if m:
        filters["min_rooms"] = int(m.group(1))
    else:
        m = re.search(r"(\d+)\s*اتاق(?!\s*خواب)", norm)
        if m:
            filters["rooms"] = int(m.group(1))
        else:
            words = {"یک": 1, "دو": 2, "سه": 3, "چهار": 4}
            for w, n in words.items():
                if re.search(w + r"\s*اتاق(?!\s*خواب)", raw):
                    filters["rooms"] = n
                    break

    # floor area: "بالای ۱۰۰ متر" / "زیر ۸۰ متراژ" / "over 120 sqm"
    m = re.search(r"(?:بالای|بیشتر از|حداقل|از)\s*([\d.]+)\s*"
                  r"(?:متر|متراژ|sqm|m2|مترمربع)", norm)
    if m:
        value = _number(m.group(1))
        if value:
            filters["min_size"] = value
    m = re.search(r"(?:زیر|کمتر از|حداکثر|تا)\s*([\d.]+)\s*"
                  r"(?:متر|متراژ|sqm|m2|مترمربع)", norm)
    if m:
        value = _number(m.group(1))
        if value:
            filters["max_size"] = value

    # budget: "زیر ۵ میلیارد" / "تا 5,000,000,000"
    m = re.search(r"(?:زیر|تا|حداکثر|کمتر از|below|under|max|less than|up to|budget)\s*"
                  r"([\d.,]+\s*(?:billion|bil|bn|b|million|mil|mn|m|k|میلیارد|میلیون)?)",
                  lowered)
    if m:
        value = _number(m.group(1))
        if value:
            filters["max_price"] = value
    else:
        # "5B price" / "2 billion budget" without a preposition
        m = re.search(r"([\d.,]+)\s*(billion|bil|bn|b|million|mil|mn|m|k)\b", lowered)
        if m:
            value = _number(m.group(0))
            if value:
                filters["max_price"] = value

    # parking: "پارکینگ دارد" / "with parking"
    if re.search(r"پارکینگ|parking", lowered) and not re.search(
            r"بدون پارکینگ|without parking|no parking", lowered):
        filters["require_parking"] = True

    # city: look for a known city in the catalogue ("در رشت")
    try:
        cities = sorted({row.get("city", "") for row in _load() if row.get("city")})
    except Exception:
        cities = []
    for name in cities:
        if name and name in raw:
            filters["city"] = name
            break

    # district: look for known areas in the catalogue
    try:
        areas = sorted({row.get("area", "") for row in _load() if row.get("area")})
    except Exception:
        areas = []
    for district in areas:
        if district and district in raw:
            filters["area"] = district
            break

    # superlatives: "گران‌ترین واحد" means one best row, not the whole catalogue.
    super_patterns = (
        (r"گران‌?ترین|گران ترین|بیشترین قیمت|most expensive|highest price", "price_desc"),
        (r"ارزان‌?ترین|کم‌ترین قیمت|cheapest|lowest price", "price_asc"),
        (r"بزرگ‌?ترین|بزرگ ترین|most spacious|biggest", "size_desc"),
        (r"کوچک‌?ترین|کوچک ترین|smallest", "size_asc"),
    )
    for pattern, name in super_patterns:
        if re.search(pattern, lowered):
            filters["sort"] = name
            # A list request ("لیست همه") keeps several rows; a plain
            # superlative question wants the single answer.
            if not re.search(r"لیست|فهرست|همه|\ball\b|\blist\b", lowered):
                filters["limit"] = 1
            break

    return filters


if __name__ == "__main__":
    print(search_properties(""))
