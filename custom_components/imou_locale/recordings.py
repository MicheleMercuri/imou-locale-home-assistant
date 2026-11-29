"""Query recording metadata over the authenticated camera connection, on demand."""
import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime

from .api import CameraError, CameraRejected, InvalidAuth
from ._vendor.protocol import CompletedDuringCancellation

STAMP = "%Y-%m-%d %H:%M:%S"


@dataclass(frozen=True, slots=True)
class RecordingIndex:
    clips: list[tuple[datetime, datetime]]
    complete: bool


async def _release_finder(client, rpc, finder, session):
    """Keep the transaction open until the camera handle has been released."""
    async def release():
        for method in ("mediaFileFind.close", "mediaFileFind.destroy"):
            if not session or client.session_id != session:
                return
            with suppress(CameraError):
                await rpc(method, object_id=finder)

    task = asyncio.create_task(release())
    interrupted = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            interrupted = True
    task.result()
    if interrupted:
        raise asyncio.CancelledError


async def list_clips(client, start, end):
    if start > end:
        raise ValueError("Intervallo non valido")
    results = set()
    complete = False
    async with client.transaction() as rpc:
        try:
            factory = await rpc("mediaFileFind.factory.create")
        except CompletedDuringCancellation as cancelled:
            finder = cancelled.response.get("result")
            if type(finder) is int and finder > 0:
                await _release_finder(client, rpc, finder, client.session_id)
            raise
        finder = factory.get("result")
        if type(finder) is not int or finder <= 0:
            raise CameraError("La telecamera non espone la ricerca delle registrazioni")
        session = client.session_id
        try:
            await rpc("mediaFileFind.findFile", {"condition": {
                "Channel": 0, "Dirs": [], "Types": ["dav"], "Order": "Descent",
                "Flags": ["Timing", "Event", "Manual", "Marker"],
                "StartTime": start.strftime(STAMP), "EndTime": end.strftime(STAMP),
            }}, object_id=finder)
            # One directory covers one hour. Guard against non-advancing firmware cursors.
            seen = set()
            all_rows_valid = True
            for _ in range(40):
                try:
                    reply = await rpc("mediaFileFind.findNextFile", {"count": 100}, object_id=finder)
                except InvalidAuth:
                    raise
                except CameraRejected:
                    # Some firmware returns false at EOF. It can also mean a failed query.
                    break
                except CameraError:
                    if not seen:
                        raise
                    break
                params = reply.get("params")
                if not isinstance(params, dict):
                    break
                rows = params.get("infos")
                found = params.get("found")
                if type(found) is int and found == 0 and (rows is None or rows == []):
                    complete = all_rows_valid
                    break
                if not isinstance(rows, list) or not rows:
                    break
                if found is not None and (type(found) is not int or found != len(rows)):
                    all_rows_valid = False
                page_times = set()
                for row in rows:
                    if not isinstance(row, dict):
                        all_rows_valid = False
                        continue
                    try:
                        a = datetime.strptime(row["StartTime"], STAMP)
                        b = datetime.strptime(row["EndTime"], STAMP)
                    except (KeyError, ValueError, TypeError):
                        all_rows_valid = False
                        continue
                    if a < b:
                        interval = (a, b)
                        if interval in page_times or interval in seen:
                            # Equal timestamps cannot distinguish overlapping pages from two files.
                            all_rows_valid = False
                        page_times.add(interval)
                    else:
                        all_rows_valid = False
                if not page_times.difference(seen):
                    break
                seen.update(page_times)
                results.update((a, b) for a, b in page_times if a <= end and b >= start)
        finally:
            await _release_finder(client, rpc, finder, session)
    return RecordingIndex(sorted(results, reverse=True), complete)
