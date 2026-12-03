"""Regular NYSE/Nasdaq equity sessions, in Eastern time; update before 2029.

Sources: https://www.nyse.com/trade/hours-calendars
https://www.nasdaq.com/market-activity/stock-market-holiday-schedule
"""
import datetime as dt
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
SEOUL = ZoneInfo("Asia/Seoul")
HOLIDAYS = {
    2026: "01-01 01-19 02-16 04-03 05-25 06-19 07-03 09-07 11-26 12-25",
    2027: "01-01 01-18 02-15 03-26 05-31 06-18 07-05 09-06 11-25 12-24",
    2028: "01-17 02-21 04-14 05-29 06-19 07-04 09-04 11-23 12-25",
}
EARLY_CLOSES = {"2026-11-27", "2026-12-24", "2027-11-26", "2028-07-03", "2028-11-24"}


def market_close(session):
    day = dt.date.fromisoformat(session)
    if day.year not in HOLIDAYS:
        raise RuntimeError(f"market_calendar_year_not_supported:{day.year}")
    if day.weekday() >= 5 or session[5:] in HOLIDAYS[day.year].split():
        return None
    return dt.datetime.combine(day, dt.time(13 if session in EARLY_CLOSES else 16), tzinfo=NY)


def previous_market_date(session):
    day = dt.date.fromisoformat(session)
    while True:
        day -= dt.timedelta(days=1)
        if market_close(day.isoformat()) is not None:
            return day.isoformat()


def scheduled_market_date(now):
    local = now.astimezone(SEOUL)
    if local.time() < dt.time(8, 30):
        return None
    session = (local.date() - dt.timedelta(days=1)).isoformat()
    close = market_close(session)
    return session if close is not None and now >= close else None
