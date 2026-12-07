"""Dated Cboe VIX spot dissemination rules, not the options trading schedule."""

from datetime import date, time

VIX_PUBLICATION_PROFILE = "cboe-vix-spot-v6"
VIX_FIRST_VERIFIED = date(2026, 2, 26)
VIX_VERIFIED_THROUGH = date(2027, 12, 31)
VIX_GTH = (time(3, 15), time(9, 25))
VIX_RTH = (time(9, 31), time(16, 15))
VIX_METHODOLOGY = "https://cdn.cboe.com/resources/indices/governance/Volatility_Index_Methodology_Cboe_Volatility_Index.pdf"
VIX_OPTIONS_HOURS = "https://www.cboe.com/about/hours/us-options/"
# Neither options session is scheduled on these dates. Other holidays have GTH
# or a short RTH. Keep their spot publication times unknown until evidenced.
VIX_CLOSED = frozenset(
    (date(2026, 4, 3), date(2026, 12, 25), date(2027, 1, 1), date(2027, 3, 26), date(2027, 12, 24))
)
VIX_UNVERIFIED = frozenset(
    (
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 11, 27),
        date(2026, 12, 24),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 5, 31),
        date(2027, 6, 18),
        date(2027, 7, 5),
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 11, 26),
    )
)
