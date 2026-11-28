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
"""Disk-backed working storage for large transient files.

Everything big and short-lived lives under ``paths.work_dir()``, never in ``/tmp``
(RAM-backed on Fedora, 3 GB inside the Flatpak sandbox):

- ``uploads/<file_id>/``: uploaded sources (``file_storage``);
- ``jobs/<hex>/``: one folder per print job, PDF, PRN and temporary rasters,
  removed when the job ends;
- ``tmp/``: ``tempfile``'s directory for the whole backend process, so that the
  multipart spool of the HTTP server (Starlette writes every upload larger than
  1 MB to a ``tempfile``), Convert, chart building and the subprocesses they start
  (``TMPDIR``) all stay on disk.
"""
from __future__ import annotations

import logging
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Optional

from webapp.backend import paths

logger = logging.getLogger(__name__)

MAX_AGE_S = 24 * 3600


def root() -> Path:
    return paths.work_dir()


def tmp_dir() -> Path:
    return root() / "tmp"


def jobs_dir() -> Path:
    return root() / "jobs"


def purge_older_than(directory: Path, max_age_s: float = MAX_AGE_S) -> int:
    """Remove entries of ``directory`` not modified for ``max_age_s``."""
    if not directory.is_dir():
        return 0
    cutoff = time.time() - max_age_s
    removed = 0
    for child in directory.iterdir():
        try:
            if child.lstat().st_mtime >= cutoff:
                continue
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass
    return removed


def new_job_dir() -> Path:
    """A fresh folder for one print job (its PDF, PRN, temporary rasters)."""
    d = jobs_dir() / uuid.uuid4().hex
    d.mkdir(parents=True, exist_ok=False)
    return d


def setup() -> dict:
    """Create the working folders, point ``tempfile`` and ``TMPDIR`` at ``tmp/``, purge
    leftovers older than a day. Returns what ``restore`` needs to undo the redirection."""
    previous = {"tempdir": tempfile.tempdir, "TMPDIR": os.environ.get("TMPDIR")}
    for d in (root(), tmp_dir(), jobs_dir()):
        d.mkdir(parents=True, exist_ok=True)
    purged = purge_older_than(tmp_dir()) + purge_older_than(jobs_dir())
    tempfile.tempdir = str(tmp_dir())
    os.environ["TMPDIR"] = str(tmp_dir())
    fstype = paths.filesystem_type(root())
    logger.info("Working storage: %s (%s)%s", root(), fstype or "unknown filesystem",
                f", {purged} stale entries removed" if purged else "")
    if fstype in ("tmpfs", "ramfs"):
        logger.warning("Working storage %s is on %s (memory): large prints will use RAM. "
                       "Set FREEGLAZ_WORK_DIR to a folder on disk.", root(), fstype)
    return previous


def restore(previous: Optional[dict]) -> None:
    """Undo ``setup``'s redirection (end of the backend's lifespan)."""
    if previous is None:
        return
    tempfile.tempdir = previous["tempdir"]
    if previous["TMPDIR"] is None:
        os.environ.pop("TMPDIR", None)
    else:
        os.environ["TMPDIR"] = previous["TMPDIR"]


def cleanup_jobs() -> None:
    """Remove every job folder (backend shutdown, after the jobs were stopped)."""
    if jobs_dir().is_dir():
        shutil.rmtree(jobs_dir(), ignore_errors=True)
