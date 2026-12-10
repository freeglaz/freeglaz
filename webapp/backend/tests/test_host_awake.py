"""Keeping the computer awake during a SOL session (services/host_awake.py): every branch
simulated, release on normal exit and on exception, never an error for the session."""
import subprocess
import sys
from types import SimpleNamespace

import pytest

from webapp.backend.services import host_awake as ha


class _Popen:
    instances = []

    def __init__(self, argv, exits_at_once=False, **kw):
        self.argv, self.kw, self.pid = argv, kw, 4242
        self.exits_at_once, self.returncode, self.waits = exits_at_once, None, []
        _Popen.instances.append(self)

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self.exits_at_once:
            self.returncode = 1
            return 1
        if len(self.waits) == 1:
            raise subprocess.TimeoutExpired(self.argv, timeout)
        return 0


@pytest.fixture
def child(monkeypatch):
    _Popen.instances = []
    killed = []
    monkeypatch.setattr(ha.subprocess, "Popen", _Popen)
    monkeypatch.setattr(ha.os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    return killed


def _which(found):
    return lambda name: f"/usr/bin/{name}" if name in found else None


def test_linux_systemd_inhibit(monkeypatch, child):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delitem(sys.modules, "gi", raising=False)
    monkeypatch.setattr(ha.shutil, "which", _which({"systemd-inhibit"}))
    assert ha.available()
    with ha.keep_awake("measuring") as ok:
        assert ok and not child
    p, = _Popen.instances
    assert p.argv[:5] == ["/usr/bin/systemd-inhibit", "--what=sleep", "--who=freeglaz",
                          "--why=measuring", "--mode=block"]
    assert p.argv[5:7] == ["tail", f"--pid={ha.os.getpid()}"]      # ends with our process
    assert p.kw["start_new_session"] and child == [(4242, ha.signal.SIGTERM)]


def test_released_on_exception(monkeypatch, child):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delitem(sys.modules, "gi", raising=False)
    monkeypatch.setattr(ha.shutil, "which", _which({"systemd-inhibit"}))
    with pytest.raises(RuntimeError):
        with ha.keep_awake("measuring"):
            raise RuntimeError("session failed")
    assert child == [(4242, ha.signal.SIGTERM)]


def test_helper_refused_at_once(monkeypatch, child):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delitem(sys.modules, "gi", raising=False)
    monkeypatch.setattr(ha.shutil, "which", _which({"systemd-inhibit"}))
    monkeypatch.setattr(ha.subprocess, "Popen",
                        lambda argv, **kw: _Popen(argv, exits_at_once=True, **kw))
    with ha.keep_awake("measuring") as ok:
        assert ok is False
    assert child == []


def test_linux_portal_when_the_desktop_app_loaded_gi(monkeypatch, child):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setitem(sys.modules, "gi", SimpleNamespace())
    monkeypatch.setattr(ha.shutil, "which", _which(set()))
    released = []
    monkeypatch.setattr(ha, "_portal", lambda reason: lambda: released.append(reason))
    assert ha.available()
    with ha.keep_awake("measuring") as ok:
        assert ok and not released
    assert released == ["measuring"] and _Popen.instances == []


def test_linux_portal_missing_falls_back_to_systemd_inhibit(monkeypatch, child):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setitem(sys.modules, "gi", SimpleNamespace())
    monkeypatch.setattr(ha.shutil, "which", _which({"systemd-inhibit"}))

    def no_portal(reason):
        raise RuntimeError("org.freedesktop.portal.Desktop not provided")
    monkeypatch.setattr(ha, "_portal", no_portal)
    with ha.keep_awake("measuring") as ok:
        assert ok
    assert _Popen.instances[0].argv[0] == "/usr/bin/systemd-inhibit"


def test_portal_calls():
    calls = []

    class Bus:
        def call_sync(self, *a):
            calls.append(a)
            return SimpleNamespace(unpack=lambda: ("/org/freedesktop/portal/desktop/request/1_1/t",))

    gio = SimpleNamespace(bus_get_sync=lambda *a: Bus(), BusType=SimpleNamespace(SESSION=1),
                          DBusCallFlags=SimpleNamespace(NONE=0))
    glib = SimpleNamespace(Variant=lambda sig, v: (sig, v), VariantType=lambda sig: sig)
    release = ha._portal("measuring", gio, glib)
    inhibit = calls[0]
    assert inhibit[:4] == ("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                           "org.freedesktop.portal.Inhibit", "Inhibit")
    sig, (window, flags, options) = inhibit[4]
    assert sig == "(sua{sv})" and window == "" and flags == 4
    assert options == {"reason": ("s", "measuring")}
    release()
    assert calls[1][1:4] == ("/org/freedesktop/portal/desktop/request/1_1/t",
                             "org.freedesktop.portal.Request", "Close")


def test_macos_caffeinate(monkeypatch, child):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(ha.shutil, "which", _which({"caffeinate"}))
    assert ha.available()
    with ha.keep_awake("measuring") as ok:
        assert ok
    assert _Popen.instances[0].argv == ["/usr/bin/caffeinate", "-i", "-w", str(ha.os.getpid())]
    assert child == [(4242, ha.signal.SIGTERM)]


def test_windows_execution_state(monkeypatch):
    states = []
    kernel32 = SimpleNamespace(SetThreadExecutionState=lambda f: states.append(f) or 0x80000000)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ha, "_kernel32", lambda: kernel32)
    assert ha.available()
    with pytest.raises(ValueError):
        with ha.keep_awake("measuring") as ok:
            assert ok and states == [0x80000001]
            raise ValueError
    assert states == [0x80000001, 0x80000000]


def test_windows_refused(monkeypatch):
    kernel32 = SimpleNamespace(SetThreadExecutionState=lambda f: 0)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ha, "_kernel32", lambda: kernel32)
    with ha.keep_awake("measuring") as ok:
        assert ok is False


def test_nothing_available(monkeypatch, child):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delitem(sys.modules, "gi", raising=False)
    monkeypatch.setattr(ha.shutil, "which", _which(set()))
    assert not ha.available()
    with ha.keep_awake("measuring") as ok:
        assert ok is False


def test_acquire_or_release_errors_never_reach_the_session(monkeypatch):
    def boom(reason):
        raise OSError("no dbus")
    monkeypatch.setattr(ha, "_acquire", boom)
    with ha.keep_awake("measuring") as ok:
        assert ok is False

    def bad_release():
        raise OSError("gone")
    monkeypatch.setattr(ha, "_acquire", lambda reason: bad_release)
    with ha.keep_awake("measuring") as ok:
        assert ok


# ── real helper processes (not on Windows: no process groups, no helper there) ───────────
def _real_children(monkeypatch):
    made, real = [], subprocess.Popen

    def popen(*a, **k):
        made.append(real(*a, **k))
        return made[-1]
    monkeypatch.setattr(ha.subprocess, "Popen", popen)
    return made


@pytest.mark.skipif(sys.platform == "win32", reason="no helper process on Windows")
def test_a_real_helper_stops_when_asked(monkeypatch):
    made = _real_children(monkeypatch)
    release = ha._child(["sleep", "30"])
    assert release is not None and made[0].poll() is None
    release()
    assert made[0].poll() == -ha.signal.SIGTERM


@pytest.mark.skipif(sys.platform == "win32", reason="no helper process on Windows")
def test_a_real_helper_that_does_not_stop_is_killed(monkeypatch, caplog):
    import time
    made = _real_children(monkeypatch)
    monkeypatch.setattr(ha, "_RELEASE_WAIT_S", 0.5)
    release = ha._child(["sh", "-c", 'trap "" TERM; exec sleep 30'])
    assert release is not None and made[0].poll() is None
    t0 = time.monotonic()
    release()
    assert made[0].poll() == -ha.signal.SIGKILL and time.monotonic() - t0 < 3
    assert any("did not stop when asked: killed" in r.getMessage() for r in caplog.records)


def test_taking_and_letting_go_are_logged(monkeypatch, child, caplog):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(ha.shutil, "which", _which({"caffeinate"}))
    with caplog.at_level("INFO", logger=ha.__name__):
        with ha.keep_awake("measuring") as ok:
            assert ok
    assert [r.getMessage() for r in caplog.records] == [
        "sleep prevented by caffeinate (pid 4242)", "computer kept awake (measuring)",
        "computer no longer kept awake (measuring)"]
