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

"""Single source of truth for the writable runtime-data directory.

Logs, settings, the job mapping, the paper snapshot and job previews are all
written under this directory. It defaults to ``webapp/data`` next to the
source, which is writable for a source or dev install.

Overridable via the ``FREEGLAZ_DATA_DIR`` environment variable so a *read-only*
install can redirect writes to a user-writable location — a bundled macOS
``.app`` in ``/Applications`` (its Contents are read-only), a system package,
or any install where the package directory is not writable. The bundled app
sets this before importing the backend (see ``packaging/macos/entry.py``).

Note: user-facing data (custom profiles, config) already lives in the home
directory (``~/Documents/freeglaz``, ``~/.freeglazrc.toml``,
``~/Library/ColorSync/Profiles``) and is unaffected by this — only the
webapp's internal runtime state is covered here.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# webapp/data — this file is webapp/backend/paths.py, so parent.parent is webapp/.
_DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def data_dir() -> Path:
    """Return the writable runtime-data directory (``FREEGLAZ_DATA_DIR`` or default)."""
    env = os.environ.get("FREEGLAZ_DATA_DIR")
    return Path(env).expanduser() if env else _DEFAULT_DATA_DIR


def work_dir(platform: str | None = None, env: dict | None = None) -> Path:
    """Disk-backed directory for large transient files: uploads, print job files
    (PDF, PRN, temporary rasters) and every ``tempfile`` of the backend, including
    the multipart spool of the HTTP server.

    Never ``/tmp``: it is a RAM-backed tmpfs on Fedora and other distributions, and
    inside the Flatpak sandbox it lives on the 3 GB tmpfs of ``$XDG_RUNTIME_DIR``.
    ``FREEGLAZ_WORK_DIR`` overrides; otherwise the user cache directory:
    - Linux: ``$XDG_CACHE_HOME/freeglaz/work`` (``~/.var/app/<id>/cache`` in the
      Flatpak, on disk), else ``~/.cache/freeglaz/work``;
    - macOS: ``~/Library/Caches/freeglaz/work``;
    - Windows: ``%LOCALAPPDATA%/freeglaz/work``.
    """
    env = os.environ if env is None else env
    override = env.get("FREEGLAZ_WORK_DIR")
    if override:
        return Path(override).expanduser()
    p = platform or sys.platform
    if p == "darwin":
        return Path.home() / "Library" / "Caches" / "freeglaz" / "work"
    if p.startswith("win"):
        base = env.get("LOCALAPPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Local") / "freeglaz" / "work"
    cache = env.get("XDG_CACHE_HOME")
    return (Path(cache).expanduser() if cache else Path.home() / ".cache") / "freeglaz" / "work"


def filesystem_type(path: Path) -> str | None:
    """Filesystem type holding ``path`` (Linux, from /proc/self/mounts), else None."""
    try:
        target = str(Path(path).resolve())
        best, fstype = "", None
        with open("/proc/self/mounts", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mnt = parts[1].replace("\\040", " ")
                if (target == mnt or target.startswith(mnt.rstrip("/") + "/")) and len(mnt) >= len(best):
                    best, fstype = mnt, parts[2]
        return fstype
    except OSError:
        return None
