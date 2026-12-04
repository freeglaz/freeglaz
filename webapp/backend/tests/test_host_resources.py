# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""What host_resources reads from the system, on fake system files (freeglaz note 199).

The PDF path refuses a print only when its minimum exceeds the hard ceiling read here: the
cgroup walk, the swap a cgroup allows, /proc/meminfo, the mount table and macOS' vm_stat are
checked on files written for the test, never on the machine's own.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from lib.z9_client import host_resources as hr

GIB = 1 << 30


def _cgroup(tmp_path, levels: dict) -> tuple:
    """A fake /sys/fs/cgroup: ``levels`` maps a path under the root ("" for the root) to its
    files ({"memory.max": "8589934592", ...}); the process sits in the deepest one."""
    root = tmp_path / "cgroup"
    for rel, files in levels.items():
        node = root / rel
        node.mkdir(parents=True, exist_ok=True)
        for name, value in files.items():
            (node / name).write_text(value + "\n")
    deepest = max(levels, key=lambda r: r.count("/") + (1 if r else 0))
    proc = tmp_path / "proc_cgroup"
    proc.write_text(f"0::/{deepest}\n")
    return proc, root


def test_the_tightest_level_wins_with_its_swap(tmp_path):
    proc, root = _cgroup(tmp_path, {
        "": {},
        "user.slice": {"memory.max": str(6 * GIB), "memory.current": str(5 * GIB),
                       "memory.swap.max": "max"},
        "user.slice/app.scope": {"memory.max": str(8 * GIB), "memory.current": str(2 * GIB),
                                 "memory.swap.max": str(1 * GIB)},
    })
    left, hard = hr._cgroup_limits(proc, root)
    assert left == 1 * GIB                     # the parent has 1 GiB left, the scope 6
    assert hard == 9 * GIB                     # the scope: 8 GiB + 1 GiB of swap; the parent's
                                               # unlimited swap sets no hard limit


def test_a_cgroup_whose_swap_is_not_accounted_sets_no_hard_limit(tmp_path):
    proc, root = _cgroup(tmp_path, {"": {}, "a.scope": {"memory.max": str(4 * GIB),
                                                          "memory.current": str(GIB)}})
    left, hard = hr._cgroup_limits(proc, root)
    assert left == 3 * GIB and hard is None    # it may swap beyond memory.max: no refusal on it


def test_no_limit_or_no_cgroup_v2(tmp_path):
    proc, root = _cgroup(tmp_path, {"": {}, "a.scope": {"memory.max": "max"}})
    assert hr._cgroup_limits(proc, root) == (None, None)
    v1 = tmp_path / "v1"
    v1.write_text("12:memory:/user.slice\n")
    assert hr._cgroup_limits(v1, root) == (None, None)
    assert hr._cgroup_limits(tmp_path / "absent", root) == (None, None)


def test_linux_combines_meminfo_and_the_cgroup(tmp_path, monkeypatch):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       32000000 kB\nMemAvailable:   20000000 kB\n"
                       "SwapTotal:       8000000 kB\nHugePages_Total:       0\n")
    info = hr._meminfo(meminfo)
    assert info["MemTotal"] == 32_000_000 * 1024 and info["HugePages_Total"] == 0
    monkeypatch.setattr(hr, "_meminfo", lambda: info)
    monkeypatch.setattr(hr, "_cgroup_limits", lambda: (None, None))
    m = hr._linux()
    assert (m.available, m.ceiling) == (20_000_000 * 1024, 40_000_000 * 1024)
    monkeypatch.setattr(hr, "_cgroup_limits", lambda: (2 * GIB, 5 * GIB))
    m = hr._linux()
    assert (m.available, m.ceiling, m.source) == (2 * GIB, 5 * GIB, "linux")


def test_memory_never_raises(monkeypatch):
    monkeypatch.setattr(hr.sys, "platform", "linux")
    monkeypatch.setattr(hr, "_linux", lambda: 1 / 0)
    assert hr.memory() == hr.Memory(None, None, None, "unknown")


@pytest.mark.parametrize("target,expected", [
    ("/tmp/job", True), ("/home/user/work", False), ("/media/My Disk/x", False),
    ("/dev/shm/x", True)])
def test_a_folder_held_in_memory_is_recognised(tmp_path, monkeypatch, target, expected):
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        "22 1 259:3 / / rw,relatime shared:1 - ext4 /dev/nvme0n1p3 rw\n"
        "30 22 0:27 / /tmp rw,nosuid shared:5 - tmpfs tmpfs rw\n"
        "31 22 0:28 / /dev/shm rw shared:6 - tmpfs tmpfs rw\n"
        "40 22 8:1 / /media/My\\040Disk rw shared:9 - vfat /dev/sda1 rw\n")
    class Fake:                                    # a path as given, already resolved
        def __init__(self, p):
            self.p = p

        def resolve(self):
            return self.p
    monkeypatch.setattr(hr, "_existing", Fake)
    assert hr.ram_backed(target, mountinfo) is expected


def test_macos_counts_free_inactive_speculative_and_purgeable_pages(monkeypatch):
    out = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
           "Pages free:                               100.\n"
           "Pages active:                             999.\n"
           "Pages inactive:                           200.\n"
           "Pages speculative:                         30.\n"
           "Pages purgeable:                            4.\n"
           "Pages wired down:                         888.\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, stdout=out, stderr=""))
    monkeypatch.setattr(hr.os, "sysconf", lambda name: {"SC_PHYS_PAGES": 1000,
                                                        "SC_PAGE_SIZE": 16384}[name])
    m = hr._macos()
    assert m.available == (100 + 200 + 30 + 4) * 16384
    assert m.total == 1000 * 16384 and m.ceiling is None            # no hard ceiling: never refused
