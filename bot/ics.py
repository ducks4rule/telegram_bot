import logging
from datetime import date, datetime

import httpx
import icalendar
import recurring_ical_events

from bot.config import CONSTANTS

logger = logging.getLogger(__name__)


async def fetch_ics_events(url: str, range_start: date, range_end: date,
                           default_category: str | None = None) -> list[dict]:
    async with httpx.AsyncClient(timeout=CONSTANTS["http_timeout"], follow_redirects=True) as client:
        resp = await client.get(url)
        resp.raise_for_status()

    cal = icalendar.Calendar.from_ical(resp.content)
    events = recurring_ical_events.of(cal).between(range_start, range_end)

    items = []
    for event in events:
        summary = str(event.get("SUMMARY", ""))
        if not summary:
            continue

        status = str(event.get("STATUS", "")).upper()
        if status == "CANCELLED":
            continue

        dtstart = event.get("DTSTART")
        if dtstart:
            dt = dtstart.dt
            if isinstance(dt, datetime):
                event_date = dt.date().isoformat()
            elif isinstance(dt, date):
                event_date = dt.isoformat()
            else:
                event_date = str(dt)
        else:
            event_date = ""

        location = str(event.get("LOCATION", ""))
        description = str(event.get("DESCRIPTION", ""))
        # Trim long descriptions to first line
        if description:
            first_line = description.split("\n")[0].strip()
            if len(first_line) > 200:
                first_line = first_line[:197] + "..."
            description = first_line

        items.append({
            "title": summary,
            "date": event_date,
            "category": default_category or "",
            "venue": location,
            "description": description,
            "url": None,
        })

    return items
