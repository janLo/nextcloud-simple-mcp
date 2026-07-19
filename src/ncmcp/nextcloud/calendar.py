"""Calendar, via `caldav`'s native async client (`caldav.aio.AsyncDAVClient`)
against `/remote.php/dav/` with a Bearer token (proven working in Phase 0).
Genuinely async — no thread offloading needed, unlike webdav.py.
"""

from __future__ import annotations

from datetime import datetime

from caldav.aio import AsyncDAVClient
from caldav.collection import Calendar
from caldav.calendarobjectresource import Event

from .context import NextcloudUserContext


def _client(ctx: NextcloudUserContext) -> AsyncDAVClient:
    root = f"{ctx.base_url}/remote.php/dav/"
    return AsyncDAVClient(url=root, password=ctx.access_token, auth_type="bearer")


def _cal_id(calendar: Calendar) -> str:
    return str(calendar.url).rstrip("/").rsplit("/", 1)[-1]


async def _get_calendar(client: AsyncDAVClient, calendar_id: str) -> Calendar:
    principal = await client.principal()
    for cal in await principal.calendars():
        if _cal_id(cal) == calendar_id:
            return cal
    raise LookupError(f"calendar not found: {calendar_id}")


def _event_summary(event: Event) -> dict:
    comp = event.icalendar_component
    start = comp.get("dtstart")
    end = comp.get("dtend")
    return {
        "uid": str(comp.get("uid")) if comp.get("uid") else None,
        "summary": str(comp.get("summary")) if comp.get("summary") else None,
        "start": start.dt.isoformat() if start else None,
        "end": end.dt.isoformat() if end else None,
        "location": str(comp.get("location")) if comp.get("location") else None,
        "description": str(comp.get("description")) if comp.get("description") else None,
    }


async def list_calendars(ctx: NextcloudUserContext) -> list[dict]:
    async with _client(ctx) as client:
        principal = await client.principal()
        calendars = await principal.calendars()
        # `.name` is a deprecated sync-only property that returns an unawaited
        # coroutine under the async client — use get_display_name() instead.
        return [
            {"id": _cal_id(c), "name": await c.get_display_name()} for c in calendars
        ]


async def list_events(
    ctx: NextcloudUserContext, calendar_id: str, start: datetime, end: datetime
) -> list[dict]:
    async with _client(ctx) as client:
        calendar = await _get_calendar(client, calendar_id)
        events = await calendar.search(start=start, end=end, event=True, expand=True)
        return [_event_summary(e) for e in events]


async def get_event(ctx: NextcloudUserContext, calendar_id: str, uid: str) -> dict:
    async with _client(ctx) as client:
        calendar = await _get_calendar(client, calendar_id)
        event = await calendar.get_event_by_uid(uid)
        return _event_summary(event)


async def create_event(
    ctx: NextcloudUserContext,
    calendar_id: str,
    summary: str,
    start: datetime,
    end: datetime,
    description: str | None = None,
    location: str | None = None,
) -> dict:
    async with _client(ctx) as client:
        calendar = await _get_calendar(client, calendar_id)
        kwargs = {"dtstart": start, "dtend": end, "summary": summary}
        if description:
            kwargs["description"] = description
        if location:
            kwargs["location"] = location
        event = await calendar.add_event(**kwargs)
        return _event_summary(event)


async def update_event(
    ctx: NextcloudUserContext,
    calendar_id: str,
    uid: str,
    summary: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    description: str | None = None,
    location: str | None = None,
) -> dict:
    async with _client(ctx) as client:
        calendar = await _get_calendar(client, calendar_id)
        event = await calendar.get_event_by_uid(uid)
        comp = event.icalendar_component
        if summary is not None:
            comp["summary"] = summary
        if start is not None:
            comp["dtstart"] = start
        if end is not None:
            comp["dtend"] = end
        if description is not None:
            comp["description"] = description
        if location is not None:
            comp["location"] = location
        await event.save()
        return _event_summary(event)


async def delete_event(ctx: NextcloudUserContext, calendar_id: str, uid: str) -> None:
    async with _client(ctx) as client:
        calendar = await _get_calendar(client, calendar_id)
        event = await calendar.get_event_by_uid(uid)
        await event.delete()
