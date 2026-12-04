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
"""Memory and disk the process can really use now, read from the system, never guessed.

``memory()`` gives two different figures:

- ``available``: what the process could take now without making the system swap. Linux:
  ``MemAvailable``, lowered to what a cgroup memory limit still leaves (a container, a
  systemd scope, a sandbox that has one). macOS: free, inactive, speculative and purgeable
  pages (``vm_stat``). Windows: the available physical memory. None when unknown.
- ``ceiling``: the most the process could ever get, when the system makes it a hard limit.
  Linux: the cgroup limit plus the swap it allows, otherwise physical memory plus swap.
  None on macOS and Windows, whose swap grows on demand: no hard ceiling to state there.

Neither is a promise: other processes, the page cache and the allocator decide what is really
there at a given moment. ``free_space`` is the free space of the file system holding a
folder; ``ram_backed`` says whether that file system is held in memory (Linux tmpfs, ramfs),
where a file takes memory instead of disk.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class Memory:
    available: Optional[int]
    ceiling: Optional[int]
    total: Optional[int]
    source: str


def _existing(path) -> Path:
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    return p


def free_space(path) -> Optional[int]:
    """Free bytes of the file system holding ``path`` (or its nearest existing parent). None
    when unknown: an error, or a file system that gives no figures at all (some FUSE mounts
    report a size of 0 and 0 free)."""
    try:
        usage = shutil.disk_usage(_existing(path))
    except OSError:
        return None
    return None if usage.total == 0 else usage.free


def ram_backed(path, mountinfo="/proc/self/mountinfo") -> Optional[bool]:
    """Whether ``path`` lies on a file system held in memory (Linux tmpfs or ramfs). None when
    the system does not say (no /proc/self/mountinfo: macOS, Windows)."""
    try:
        lines = Path(mountinfo).read_text().splitlines()
    except OSError:
        return None
    target = str(_existing(path).resolve())
    best, fstype = -1, None
    for line in lines:
        left, _, right = line.partition(" - ")
        fields = left.split()
        if len(fields) < 5 or not right:
            continue
        mount = fields[4].replace("\\040", " ")
        if (target == mount or target.startswith(mount.rstrip("/") + "/")) and len(mount) > best:
            best, fstype = len(mount), right.split()[0]
    return None if fstype is None else fstype in ("tmpfs", "ramfs")


def _meminfo(path="/proc/meminfo") -> dict:
    out = {}
    for line in Path(path).read_text().splitlines():
        key, _, value = line.partition(":")
        parts = value.split()
        if parts:
            out[key] = int(parts[0]) * (1024 if parts[1:] == ["kB"] else 1)
    return out


def _cgroup_limits(proc_cgroup="/proc/self/cgroup", root="/sys/fs/cgroup") -> tuple:
    """(memory still allowed, hard limit with its swap) of the process's cgroup v2 and its
    ancestors, the tightest of each; (None, None) without a limit or without cgroup v2. A
    cgroup whose swap is not accounted (no ``memory.swap.max``: swap accounting off) may swap
    beyond ``memory.max``: it sets no hard limit."""
    try:
        rel = next(line[3:] for line in Path(proc_cgroup).read_text().splitlines()
                   if line.startswith("0::"))
    except (OSError, StopIteration):
        return None, None
    root = Path(root)
    node = (root / rel.strip().lstrip("/")).resolve()
    left = hard = None
    while True:
        try:
            raw_max = (node / "memory.max").read_text().strip()
        except OSError:
            raw_max = "max"
        if raw_max != "max":
            limit = int(raw_max)
            try:
                current = int((node / "memory.current").read_text())
            except (OSError, ValueError):
                current = 0
            try:
                raw_swap = (node / "memory.swap.max").read_text().strip()
                swap = None if raw_swap == "max" else int(raw_swap)
            except (OSError, ValueError):
                swap = None                         # not accounted: no hard limit known
            left = max(0, limit - current) if left is None else min(left, max(0, limit - current))
            this_hard = None if swap is None else limit + swap
            if this_hard is not None:
                hard = this_hard if hard is None else min(hard, this_hard)
        if node == root or root not in node.parents:
            break
        node = node.parent
    return left, hard


def _linux() -> Memory:
    info = _meminfo()
    total = info.get("MemTotal")
    available = info.get("MemAvailable")
    ceiling = None if total is None else total + info.get("SwapTotal", 0)
    left, hard = _cgroup_limits()
    if left is not None:
        available = left if available is None else min(available, left)
    if hard is not None:
        ceiling = hard if ceiling is None else min(ceiling, hard)
    return Memory(available, ceiling, total, "linux")


def _macos() -> Memory:
    total = available = None
    try:
        total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError):
        pass
    try:
        out = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=5).stdout
        page = int(out.split("page size of")[1].split()[0])
        counts = {}
        for line in out.splitlines()[1:]:
            key, _, value = line.partition(":")
            if value.strip().rstrip(".").isdigit():
                counts[key.strip()] = int(value.strip().rstrip("."))
        available = page * sum(counts.get(k, 0) for k in (
            "Pages free", "Pages inactive", "Pages speculative", "Pages purgeable"))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        pass
    return Memory(available, None, total, "macos")


def _windows() -> Memory:
    import ctypes

    class _Status(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    st = _Status()
    st.dwLength = ctypes.sizeof(_Status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
        return Memory(None, None, None, "windows")
    return Memory(int(st.ullAvailPhys), None, int(st.ullTotalPhys), "windows")


def memory() -> Memory:
    """The memory state now (see the module docstring); every figure None when unknown."""
    try:
        if sys.platform.startswith("linux"):
            return _linux()
        if sys.platform == "darwin":
            return _macos()
        if sys.platform == "win32":
            return _windows()
    except Exception:  # noqa: BLE001 — a probe never breaks a print: unknown instead
        pass
    return Memory(None, None, None, "unknown")
