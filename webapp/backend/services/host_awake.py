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

"""Keep the computer awake during a SOL session.

A coupled measurement keeps one connection open to the printer for up to an hour or more;
if the computer sleeps, the connection dies and the session is lost (the printer then
reports the job as failed). ``keep_awake(reason)`` prevents system sleep while it is held,
where the system allows it simply:

- Windows: ``SetThreadExecutionState`` (for the thread holding it);
- macOS: ``caffeinate -i -w <pid>``;
- Linux: the ``org.freedesktop.portal.Inhibit`` portal through Gio when the desktop app
  has loaded it (Flatpak included, no new permission); otherwise ``systemd-inhibit``
  when present;
- otherwise nothing: it yields False, and the caller has warned the user beforehand
  (``available()``).

The display may still turn off: only sleep is prevented. Taking it and letting it go are
logged. A helper process that does not stop when asked is killed; when freeglaz itself ends,
the system lets the inhibition go with it (``caffeinate -w``, ``tail --pid``, the portal's bus
connection, the thread's execution state).
"""
from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
from contextlib import contextmanager
from typing import Callable, Iterator, Optional

logger = logging.getLogger(__name__)

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001
_PORTAL_SUSPEND = 4                   # org.freedesktop.portal.Inhibit flag: suspending
_RELEASE_WAIT_S = 5.0                 # a helper asked to stop has this long before it is killed


def available() -> bool:
    """Whether ``keep_awake`` can prevent sleep on this computer."""
    if sys.platform == "win32":
        return True
    if sys.platform == "darwin":
        return shutil.which("caffeinate") is not None
    if sys.platform.startswith("linux"):
        return "gi" in sys.modules or shutil.which("systemd-inhibit") is not None
    return False


@contextmanager
def keep_awake(reason: str) -> Iterator[bool]:
    """Prevent system sleep while held. Yields True when sleep is prevented, False when it
    could not be (the session goes on). Released on exit, exception included."""
    release: Optional[Callable[[], None]] = None
    try:
        release = _acquire(reason)
        logger.info("computer %s (%s)", "kept awake" if release else "not kept awake", reason)
    except Exception as e:  # noqa: BLE001 — never stops the session
        logger.warning("cannot keep the computer awake: %s", e)
    try:
        yield release is not None
    finally:
        if release is not None:
            try:
                release()
                logger.info("computer no longer kept awake (%s)", reason)
            except Exception as e:  # noqa: BLE001
                logger.warning("keeping the computer awake: release failed: %s", e)


def _acquire(reason: str) -> Optional[Callable[[], None]]:
    if sys.platform == "win32":
        return _windows()
    if sys.platform == "darwin":
        exe = shutil.which("caffeinate")
        return _child([exe, "-i", "-w", str(os.getpid())]) if exe else None
    if sys.platform.startswith("linux"):
        if "gi" in sys.modules:
            try:
                return _portal(reason)
            except Exception as e:  # noqa: BLE001 — portal missing: try systemd-inhibit
                logger.info("inhibit portal unavailable (%s)", e)
        exe = shutil.which("systemd-inhibit")
        if exe:
            return _child([exe, "--what=sleep", "--who=freeglaz", f"--why={reason}",
                           "--mode=block", "tail", f"--pid={os.getpid()}", "-f", "/dev/null"])
    return None


def _kernel32():
    import ctypes
    return ctypes.windll.kernel32


def _windows() -> Optional[Callable[[], None]]:
    k = _kernel32()
    if not k.SetThreadExecutionState(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED):
        return None
    logger.info("sleep prevented by SetThreadExecutionState")
    return lambda: k.SetThreadExecutionState(_ES_CONTINUOUS)


def _child(argv: list) -> Optional[Callable[[], None]]:
    """A helper process that holds the inhibition while it runs (and ends with ours)."""
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        p.wait(timeout=0.5)               # refused (no permission, unknown option)
        logger.info("%s exited at once (%s)", argv[0], p.returncode)
        return None
    except subprocess.TimeoutExpired:
        pass

    def stop(sig):
        try:
            if hasattr(os, "killpg"):
                os.killpg(p.pid, sig)
            elif sig == signal.SIGTERM:
                p.terminate()
            else:
                p.kill()
        except ProcessLookupError:
            pass

    def release():
        stop(signal.SIGTERM)
        try:
            p.wait(timeout=_RELEASE_WAIT_S)
        except subprocess.TimeoutExpired:
            logger.warning("%s did not stop when asked: killed", argv[0])
            stop(getattr(signal, "SIGKILL", signal.SIGTERM))
            p.wait(timeout=_RELEASE_WAIT_S)
    logger.info("sleep prevented by %s (pid %d)", os.path.basename(argv[0]), p.pid)
    return release


def _portal(reason: str, gio=None, glib=None) -> Callable[[], None]:
    if gio is None or glib is None:
        from gi.repository import Gio as gio, GLib as glib  # noqa: N813
    bus = gio.bus_get_sync(gio.BusType.SESSION, None)
    reply = bus.call_sync(
        "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
        "org.freedesktop.portal.Inhibit", "Inhibit",
        glib.Variant("(sua{sv})", ("", _PORTAL_SUSPEND, {"reason": glib.Variant("s", reason)})),
        glib.VariantType("(o)"), gio.DBusCallFlags.NONE, 5000, None)
    handle = reply.unpack()[0]
    logger.info("sleep prevented by the inhibit portal")

    def release():
        bus.call_sync("org.freedesktop.portal.Desktop", handle,
                      "org.freedesktop.portal.Request", "Close", None, None,
                      gio.DBusCallFlags.NONE, 5000, None)
    return release
