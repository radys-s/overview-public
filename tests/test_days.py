import re
from datetime import date, datetime
from pathlib import Path

from overview import days


def test_a_day_number_has_no_leading_zero_on_every_system():
    assert days.fmt(date(2026, 12, 5), "%a %-d %b") == "Sat 5 Dec"
    assert days.fmt(datetime(2026, 12, 15, 9, 5), "%-d %b %H:%M") == "15 Dec 09:05"


def test_no_code_formats_a_date_with_a_glibc_only_flag():
    src = Path(days.__file__).parent
    flagged = re.compile(r"strftime\(\s*f?[\"'][^\"']*%-|\{[^{}:]+:[^{}]*%-[^{}]*\}")
    found = [
        f"{path.relative_to(src)}:{number}"
        for path in sorted(src.rglob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if flagged.search(line)
    ]
    assert not found, f"Windows rejects %-d in strftime; use days.fmt(when, pattern): {found}"
