"""Published NYSE Arca equity schedule for the 23-hour trading regime."""

from datetime import date

# https://www.nyse.com/trade/hours-calendars
# The first extended session opens at 21:00 New York time on December 6.
ARCA_23H_FIRST_SESSION = date(2026, 12, 7)
ARCA_23H_VERIFIED_THROUGH = date(2028, 12, 31)
ARCA_23H_HOLIDAYS = frozenset(
    (
        date(2026, 12, 25),
        date(2027, 1, 1),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 3, 26),
        date(2027, 5, 31),
        date(2027, 6, 18),
        date(2027, 7, 5),
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 12, 24),
        date(2028, 1, 17),
        date(2028, 2, 21),
        date(2028, 4, 14),
        date(2028, 5, 29),
        date(2028, 6, 19),
        date(2028, 7, 4),
        date(2028, 9, 4),
        date(2028, 11, 23),
        date(2028, 12, 25),
    )
)
ARCA_23H_EARLY_CLOSES = frozenset(
    (date(2026, 12, 24), date(2027, 11, 26), date(2028, 7, 3), date(2028, 11, 24))
)


def arca_23h_is_session(day: date) -> bool:
    return (
        ARCA_23H_FIRST_SESSION <= day <= ARCA_23H_VERIFIED_THROUGH
        and day.weekday() < 5
        and day not in ARCA_23H_HOLIDAYS
    )
