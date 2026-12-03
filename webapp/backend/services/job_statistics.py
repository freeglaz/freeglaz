# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""The mode the Z9 really recorded for each print of freeglaz (lot 187, C8; note 198, P9).

Every ordinary print then documents what the printer did with its resolution and
selectors, without any dedicated print (freeglaz note 195). Rules:
- only jobs freeglaz submitted itself (known in ``job_mapping``), on either print path
  (the queue shows the same facts for a PDF and a PCL3GUI job), once the queue shows them
  Completed;
- the statistics are matched by the job's queue identifier, never by name or time;
- read once per job: a few attempts spaced out (ATTEMPT_DELAYS_S), because the printer
  fills the mode after the engine pass, then nothing more; no polling of its own (the
  trigger is the queue snapshot the jobs subscriber already takes);
- missing statistics never change a job: the print stays a success, the mode is simply
  not shown.

With the mode come the paper size the printer reports for the job and the image size
(lot 186, freeglaz note 196: on a roll, the length of roll used), shown next to the page
freeglaz asked for (its PJL page, kept here per job when it is submitted). Neither is a
physical measurement, and neither ever makes a combination qualified.
"""
from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from typing import Callable, Optional

from lib.z9_client import job_statistics as js

logger = logging.getLogger(__name__)

ATTEMPT_DELAYS_S = (15.0, 45.0, 120.0)
MAX_ENTRIES = 200

# queue uuid (upper case) -> recorded mode (job_statistics.recorded_mode)
_recorded: "OrderedDict[str, dict]" = OrderedDict()
_seen: set[str] = set()
# queue uuid (upper case) -> page freeglaz asked for ({"length", "width"} in mm, PJL)
_requested: "OrderedDict[str, dict]" = OrderedDict()
# queue uuid (upper case) -> the document's name as uploaded (the PJL carries a safe form)
_names: "OrderedDict[str, dict]" = OrderedDict()


def recorded_for(queue_uuid: str) -> Optional[dict]:
    return _recorded.get((queue_uuid or "").upper())


def requested_page_for(queue_uuid: str) -> Optional[dict]:
    return _requested.get((queue_uuid or "").upper())


def display_name_for(queue_uuid: str) -> Optional[str]:
    entry = _names.get((queue_uuid or "").upper())
    return entry["name"] if entry else None


def expect_name(queue_uuid: str, name: Optional[str]) -> None:
    """Remember the document's name of a job freeglaz submitted, by its queue id."""
    if queue_uuid and name:
        _bounded_put(_names, queue_uuid.upper(), {"name": name})


def _bounded_put(store: "OrderedDict[str, dict]", key: str, value: dict) -> None:
    store[key] = value
    store.move_to_end(key)
    while len(store) > MAX_ENTRIES:
        store.popitem(last=False)


def _store(queue_uuid: str, mode: dict) -> None:
    _bounded_put(_recorded, queue_uuid, mode)


def expect_page(queue_uuid: str, page: Optional[dict]) -> None:
    """Remember the PJL page of a job freeglaz submitted (``job_lifecycle``), by its queue
    identifier, the same key as its statistics."""
    if queue_uuid and page:
        _bounded_put(_requested, queue_uuid.upper(), dict(page))


def reset() -> None:
    _recorded.clear()
    _seen.clear()
    _requested.clear()
    _names.clear()


class Watcher:
    """Hooked on the jobs subscriber's snapshots (``on_snapshot``)."""

    def __init__(self, reader_factory: Callable[[], object],
                 is_freeglaz_job: Optional[Callable[[str], bool]] = None,
                 delays: tuple = ATTEMPT_DELAYS_S):
        self._reader_factory = reader_factory
        self._delays = delays
        if is_freeglaz_job is None:
            from webapp.backend.services import job_mapping

            def is_freeglaz_job(uuid: str) -> bool:
                return job_mapping.lookup(uuid) is not None
        self._is_freeglaz_job = is_freeglaz_job
        self.tasks: set = set()

    def on_snapshot(self, snapshot: dict) -> None:
        """Start one bounded read for each newly completed job of freeglaz, whatever its
        print path: the queue shows the same facts for a PDF and a PCL3GUI job."""
        for job in snapshot.get("jobs") or []:
            uuid = (job.get("uuid") or "").upper()
            if (not uuid or uuid in _seen or job.get("status") != "Completed"):
                continue
            try:
                if not self._is_freeglaz_job(job.get("uuid")):
                    continue
            except Exception:  # noqa: BLE001
                continue
            _seen.add(uuid)
            task = asyncio.get_running_loop().create_task(self._record(uuid))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def _record(self, uuid: str) -> None:
        reader = None
        try:
            reader = self._reader_factory()
            for delay in self._delays:
                await asyncio.sleep(delay)
                try:
                    stats = await asyncio.to_thread(reader.read)
                except Exception as e:  # noqa: BLE001 — never affects the job
                    logger.info("Job statistics not read for %s: %s", uuid, e)
                    continue
                mode = js.recorded_mode(stats.get(uuid))
                if mode is not None:
                    _store(uuid, mode)
                    logger.info("Recorded mode of %s: %s, %s passes", uuid,
                                mode["print_resolution_setting"], mode["passes"])
                    return
            logger.info("No recorded mode for %s after %d reads", uuid, len(self._delays))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Job statistics watcher failed for %s", uuid)
        finally:
            close = getattr(reader, "close", None)
            if close is not None:
                close()


def watcher_for(z9) -> Optional[Watcher]:
    """A watcher reading the statistics of ``z9`` (None for a printer without a real host,
    such as the demo)."""
    host = getattr(z9, "host", None)
    if not host or host == "demo":
        return None
    return Watcher(lambda: js.JobStatisticsReader(host))
