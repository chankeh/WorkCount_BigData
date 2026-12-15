"""Shared school-calendar data for the server and the platform connector.

Keep this file deliberately free of third-party imports: it is bundled into
both the frozen server and the frozen platform connector.
"""
from datetime import date, timedelta


# Teaching week 1 is shared by every teacher. Keep confirmed school-calendar
# dates here instead of guessing from the first Monday in March/September.
TERM_STARTS = {
    (2024, 0): date(2024, 9, 2),
    (2024, 1): date(2025, 2, 24),
    (2025, 0): date(2025, 9, 1),
    (2025, 1): date(2026, 3, 9),
    (2026, 0): date(2026, 8, 31),
}


# Only add dates that have been confirmed for the specific term. A missing
# term deliberately means "do not remove any dates"; it must not inherit
# another year's Qingming/Labour/Dragon-Boat calendar.
SPRING_HOLIDAYS = {
    "2025-2026-2": frozenset({
        date(2026, 4, 4), date(2026, 4, 5), date(2026, 4, 6),
        date(2026, 4, 29), date(2026, 4, 30),
        date(2026, 5, 1), date(2026, 5, 2), date(2026, 5, 3),
        date(2026, 5, 4), date(2026, 5, 5),
        date(2026, 6, 19), date(2026, 6, 20), date(2026, 6, 21),
    }),
}


def spring_holiday_dates(semester: str) -> frozenset:
    return SPRING_HOLIDAYS.get(semester, frozenset())


def first_monday(year, term):
    key = (int(year), int(term))
    if key in TERM_STARTS:
        return TERM_STARTS[key]
    term_name = "第一学期" if int(term) == 0 else "第二学期"
    raise RuntimeError(
        f"{int(year)}-{int(year) + 1}学年{term_name}尚未配置开学日期；"
        "请先补充 tools/term_calendar.py 中的校历，不能按猜测日期生成个人学时"
    )


def month_key_for_date(value, term):
    if int(term) == 0:
        return "9月" if value.month in (8, 9) else "10月" if value.month == 10 else "11月" if value.month == 11 else "12-1月"
    return "3月" if value.month in (2, 3) else "4月" if value.month == 4 else "5月" if value.month == 5 else "6-7月"


def month_bucket(year, term, week):
    day = first_monday(year, term) + timedelta(days=(week - 1) * 7)
    return month_key_for_date(day, term)
