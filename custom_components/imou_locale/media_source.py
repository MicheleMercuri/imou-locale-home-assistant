"""Browse the camera’s microSD recording index without opening media streams."""
import calendar
from datetime import date, datetime, timedelta

from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import BrowseMediaSource, MediaSource, Unresolvable
from homeassistant.config_entries import ConfigEntryState
from homeassistant.util import dt as dt_util

from .api import CameraError
from .const import DOMAIN
from .recordings import list_clips
from .recordings_service import async_all_can_read

COMPACT = "%Y%m%dT%H%M%S"


async def async_get_media_source(hass):
    return ImouRecordings(hass)


def directory(identifier, title, children=None, *, expandable=True):
    return BrowseMediaSource(domain=DOMAIN, identifier=identifier, title=title,
                             media_class=MediaClass.DIRECTORY, media_content_type="",
                             can_play=False, can_expand=expandable, children=children)


class ImouRecordings(MediaSource):
    name = "Imou · Registrazioni microSD"

    def __init__(self, hass):
        super().__init__(DOMAIN)
        self.hass = hass

    async def _entry(self, entry_id):
        entry = self.hass.config_entries.async_get_entry(entry_id)
        if (entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED
                or not await async_all_can_read(self.hass, entry)):
            raise BrowseError("Telecamera non disponibile")
        return entry

    async def async_browse_media(self, item):
        now = dt_util.now().replace(tzinfo=None)
        today = now.date()
        if not item.identifier:
            entries = self.hass.config_entries.async_entries(DOMAIN)
            children = [directory(f"{e.entry_id}/year/{today.year}", e.title) for e in entries
                        if e.state is ConfigEntryState.LOADED and await async_all_can_read(self.hass, e)]
            return directory(None, self.name, children)
        try:
            eid, group, value = item.identifier.split("/")
            entry = await self._entry(eid)
            if group == "year":
                year = int(value)
                if not 1970 <= year <= today.year:
                    raise ValueError
                months = today.month if year == today.year else 12
                children = [directory(f"{eid}/month/{year}-{m:02}", f"{m:02}/{year}")
                            for m in range(months, 0, -1)]
                if year > 1970:
                    children.append(directory(f"{eid}/year/{year-1}", str(year - 1)))
                return directory(item.identifier, f"{entry.title} · {year}", children)
            if group == "month":
                month = date.fromisoformat(value + "-01")
                if month.year < 1970 or month > today:
                    raise ValueError
                last = min(date(month.year, month.month, calendar.monthrange(month.year, month.month)[1]), today)
                children = [directory(f"{eid}/day/{month.replace(day=day)}", f"{day:02}/{month.month:02}")
                            for day in range(last.day, 0, -1)]
                return directory(item.identifier, value, children)
            if group == "day":
                day = date.fromisoformat(value)
                if day.year < 1970 or day > today:
                    raise ValueError
                last_hour = now.hour if day == today else 23
                children = [directory(f"{eid}/hour/{day.isoformat()}T{h:02}", f"{h:02}:00 – {h:02}:59")
                            for h in range(last_hour, -1, -1)]
                return directory(item.identifier, day.strftime("%d/%m/%Y"), children)
            if group == "hour":
                start = datetime.strptime(value, "%Y-%m-%dT%H")
                if start.year < 1970 or start > now:
                    raise ValueError
                index = await list_clips(entry.runtime_data.client, start, min(now, start + timedelta(seconds=3599)))
                await self._entry(eid)
                children = [
                    directory(
                        f"{eid}/clip/{a.strftime(COMPACT)}-{b.strftime(COMPACT)}",
                        f"{a:%H:%M:%S} – {b:%H:%M:%S} · {b - a}",
                    )
                    for a, b in index.clips
                ]
                title = f"{start:%d/%m/%Y %H}:00"
                if not index.complete:
                    title += " · Indice incompleto"
                    children.append(directory(item.identifier, "Elenco parziale: fine indice non verificata",
                                              expandable=False))
                return directory(item.identifier, title, children)
            if group == "clip":
                a, b = (datetime.strptime(t, COMPACT) for t in value.split("-"))
                if a.year < 1970 or a >= b or a > now:
                    raise ValueError
                hour = a.replace(minute=0, second=0)
                index = await list_clips(entry.runtime_data.client, hour, min(now, hour + timedelta(seconds=3599)))
                await self._entry(eid)
                if (a, b) not in index.clips:
                    if not index.complete:
                        raise BrowseError("Indice incompleto, presenza della registrazione non verificata")
                    raise BrowseError("Registrazione assente nell’indice della scheda")
                return directory(
                    item.identifier,
                    f"{a:%d/%m/%Y %H:%M:%S} – {b:%d/%m/%Y %H:%M:%S} · Durata {b - a}",
                    [directory(f"{eid}/hour/{hour:%Y-%m-%dT%H}", "Registrazioni della stessa ora")],
                )
        except (ValueError, CameraError):
            raise BrowseError("Impossibile leggere questo intervallo sulla scheda") from None
        raise BrowseError("Cartella registrazioni non riconosciuta")

    async def async_resolve_media(self, item):
        raise Unresolvable("Per questa telecamera sono consultabili gli orari e la durata delle registrazioni.")
