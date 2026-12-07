"""Offline tests for the property catalogue. Reads nothing from the project
folder twice: the alias test reads properties.xlsx read-only, every search test
uses a throwaway workbook built in the system temp directory."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
import properties

from openpyxl import Workbook

HEADERS = ["کد", "نوع", "معامله", "منطقه", "آدرس", "متراژ", "خواب", "طبقه",
           "سال ساخت", "پارکینگ", "سند", "قیمت", "اجاره ماهیانه", "وضعیت", "توضیحات"]


def build_fixture(path, rows, guide_first=False):
    wb = Workbook()
    ws = wb.active
    ws.title = "properties"
    ws.append(HEADERS)
    for row in rows:
        ws.append(row)
    guide = wb.create_sheet("راهنما")
    guide.append(["راهنمای فایل املاک"])
    guide.append(["ستون‌ها را تغییر ندهید."])
    if guide_first:
        wb.move_sheet("راهنما", offset=-1)
    wb.save(path)


def row(code, kind, deal, area, address, size, beds, floor, year, parking,
        deed, price, rent, status, notes=""):
    return [code, kind, deal, area, address, size, beds, floor, year, parking,
            deed, price, rent, status, notes]


CASES = [    row("۱", "آپارتمان", "فروش", "امام علی", "کوچه ۳", 85, 2, 3, 1398, "دارد",
        "تک‌برگ", 4500000000, None, "موجود", "آسانسور"),
    row("۲", "آپارتمان", "فروش", "امام علی", "کوچه ۷", 110, 3, 5, 1400, "دارد",
        "شش دانگ", 6200000000, None, "موجود", "انباری"),
    row("۳", "آپارتمان", "فروش", "شهرک ولیعصر", "بلوک ۴", 65, 1, 2, 1401, "ندارد",
        "تک‌برگ", 3100000000, None, "فروخته", "فروخته شد"),
    row("۴", "آپارتمان", "اجاره", "امام علی", "کوچه ۵", 55, 1, 6, 1402, "ندارد",
        "تک‌برگ", 600000000, 4500000, "موجود", "مناسب مجرد"),
    row("۵", "زمین", "فروش", "شهرک صنعتی", "فاز ۲", 500, 0, "-", 1390, "ندارد",
        "شش دانگ", 12000000000, None, "موجود", "برق و آب"),
    row("۶", "آپارتمان", "فروش", "امام علی", "کوچه ۹", 95, 2, 4, 1396, "ندارد",
        "تک‌برگ", 4800000000, None, "نمونه", "ردیف نمونه"),
]

# Fixtures live outside the project folder. PROPS_TEST_DIR overrides the default
# system temp directory (used when a sandbox blocks %TEMP%).
_override = os.environ.get("PROPS_TEST_DIR")
if _override:
    TMP = Path(_override)
    TMP.mkdir(parents=True, exist_ok=True)
else:
    TMP = Path(tempfile.mkdtemp(prefix="props_test_"))
FIXTURE = TMP / "properties.xlsx"
build_fixture(FIXTURE, CASES)
properties.CATALOGUE = FIXTURE

import re


def codes(result: str) -> set:
    """The set of listing codes in a result. Asserting on this set (not on
    'x not in text') is what makes a filter test able to fail."""
    return set(re.findall(r"کد: (\S+)", result))

# --- 1. every column of the shipped template is recognised ----------------
real = Path(__file__).resolve().parent / "properties.xlsx"
if real.exists():
    original = properties.CATALOGUE
    properties.CATALOGUE = real
    loaded = properties._load()
    properties.CATALOGUE = original
    assert loaded, "template file produced no rows"
    missing = [k for k in properties.COL_ALIASES if k not in loaded[0]]
    assert not missing, f"template headers not mapped: {missing}"
    print(f"PASS: template headers all recognised ({len(loaded)} sample rows, "
          f"{len(loaded[0])} columns)")

# --- 2. sample and sold rows never reach a customer -----------------------
# Fixture has 6 rows: 1,2,4,5 are sellable; 3 is فروخته; 6 is نمونه.
result = properties.search_properties(property_type="آپارتمان")
assert codes(result) == {"۱", "۲", "۴"}, result
assert "نمونه" not in result and "فروخته شد" not in result, result
print(f"PASS: فروخته and نمونه rows excluded (codes={sorted(codes(result))})")

# --- 3. natural-language query end to end ----------------------------------
filters = properties.parse_natural("آپارتمان ۲ خوابه در امام علی زیر ۵ میلیارد")
result = properties.search_properties(**filters)
assert codes(result) == {"۱"}, result
assert "4,500,000,000" in result, result
print(f"PASS: natural query -> {filters}")

# --- 4. Persian decimal mark regression (۴٫۵ must stay 4.5, not 45) -------
assert properties._number("۴٫۵ میلیارد") == 4.5e9
assert properties._number("5B") == 5e9
assert properties._number("800 million") == 8e8
print("PASS: Persian decimal and English shorthand parse correctly")

# --- 5. sale vs rent ------------------------------------------------------
rent = properties.search_properties(deal="اجاره")
assert codes(rent) == {"۴"}, rent
assert "اجاره ماهیانه: 4,500,000" in rent and "قیمت: 600,000,000" in rent, rent
sale = properties.search_properties(deal="فروش")
assert codes(sale) == {"۱", "۲", "۵"}, sale
assert properties.parse_natural("یه آپارتمان اجاره‌ای می‌خوام")["deal"] == "اجاره"
assert properties.parse_natural("می‌خوام بخرم")["deal"] == "فروش"
print("PASS: فروش/اجاره separation and deposit+rent output")

# --- 6. new filters: size, parking, year ---------------------------------
size = properties.search_properties(min_size=90, max_size=120)
assert codes(size) == {"۲"}, size
parked = properties.search_properties(require_parking=True)
assert codes(parked) == {"۱", "۲"}, parked          # ۴ has no parking space
old = properties.search_properties(min_year=1399)
assert codes(old) == {"۲", "۴"}, old
print("PASS: متراژ range, پارکینگ and سال ساخت filters")

# --- 7. the exact address stays private by default ------------------------
hidden = properties.search_properties(property_type="آپارتمان")
assert codes(hidden) == {"۱", "۲", "۴"} and "کوچه ۳" not in hidden, hidden
shown = properties.search_properties(property_type="آپارتمان", include_address=True)
assert "کوچه ۳" in shown, shown
print("PASS: address hidden unless include_address=True")

# --- 8. the guide sheet does not hide the data sheet ---------------------
GUIDE_FIRST = TMP / "guide_first.xlsx"
build_fixture(GUIDE_FIRST, CASES, guide_first=True)
properties.CATALOGUE = GUIDE_FIRST
assert properties._load(), "guide sheet was read instead of the data sheet"
assert "۱" in properties.search_properties()
properties.CATALOGUE = FIXTURE
print("PASS: data sheet found even when the guide sheet is first")

# --- 9. parse_natural never invents unknown keyword arguments -------------
import inspect
allowed = set(inspect.signature(properties.search_properties).parameters)
for sentence in ("آپارتمان دوخوابه زیر ۴ میلیارد با پارکینگ",
                 "زمین ۵۰۰ متری در شهرک صنعتی",
                 "house under 5B with parking",
                 "یه مغازه می‌خوام"):
    produced = set(properties.parse_natural(sentence))
    assert produced <= allowed, f"unknown keys {produced - allowed} in {sentence!r}"
    properties.search_properties(**properties.parse_natural(sentence))
print("PASS: parse_natural output is always a valid call")

# --- 10. missing catalogue degrades gracefully ----------------------------
properties.CATALOGUE = TMP / "nope.xlsx"
assert properties.search_properties("") == "No property catalogue is available yet."
properties.CATALOGUE = FIXTURE

print("PASS: all property catalogue tests passed")
