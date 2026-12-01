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

"""Loader of the native quantisation kernel (``fgquant.c``, built by ``build.py``).

The library is looked for next to this file: the source tree after ``build.py``, the
Flatpak (built by the manifest) and the macOS bundle (PyInstaller puts it in
``lib/z9_client/native``) all use that place. It is loaded with ``ctypes`` (standard
library): no Python build dependency, no compiler on the user's machine, nothing compiled
at run time. A missing or incompatible library makes ``load()`` raise
``NativeUnavailable`` with the reason; callers report it and never fall back silently.
"""
from __future__ import annotations

import ctypes
import hashlib
import threading
from pathlib import Path
from typing import Optional

from .build import library_name

ABI_VERSION = 2
HERE = Path(__file__).resolve().parent


class NativeUnavailable(RuntimeError):
    pass


_lock = threading.Lock()
_lib: Optional[ctypes.CDLL] = None
_info: dict = {}


def library_path() -> Path:
    return HERE / library_name()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load(path: Optional[Path] = None) -> ctypes.CDLL:
    """The loaded library (cached). ``path`` overrides the default place (tests)."""
    global _lib, _info
    with _lock:
        if _lib is not None and path is None:
            return _lib
        p = Path(path) if path is not None else library_path()
        if not p.is_file():
            raise NativeUnavailable(
                f"native quantisation kernel not found ({p.name}); a source installation builds it "
                "with: python3 lib/z9_client/native/build.py")
        try:
            lib = ctypes.CDLL(str(p))
            lib.fgq_abi_version.restype = ctypes.c_int
            lib.fgq_abi_version.argtypes = []
            abi = lib.fgq_abi_version()
            if abi != ABI_VERSION:
                raise NativeUnavailable(
                    f"native quantisation kernel {p.name} has interface {abi}, {ABI_VERSION} "
                    "expected: rebuild it with lib/z9_client/native/build.py")
            lib.fgq_ostromoukhov_state_len.restype = ctypes.c_size_t
            lib.fgq_ostromoukhov_state_len.argtypes = [ctypes.c_int]
            lib.fgq_ostromoukhov_band.restype = ctypes.c_int
            lib.fgq_ostromoukhov_band.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                                  ctypes.c_int, ctypes.c_longlong, ctypes.c_void_p,
                                                  ctypes.c_int, ctypes.c_int]
        except NativeUnavailable:
            raise
        except (OSError, AttributeError) as e:
            raise NativeUnavailable(f"native quantisation kernel {p.name} cannot be loaded: {e}") from e
        # An explicit path (tests) becomes the loaded library too.
        _lib, _info = lib, {"library": p.name, "sha256": _sha256(p), "abi": abi}
        return lib


def info() -> dict:
    """Name, SHA-256 and interface version of the loaded library ({} before ``load``)."""
    return dict(_info)


def status() -> tuple:
    """``(True, "")`` when the kernel loads, else ``(False, reason)``."""
    try:
        load()
        return True, ""
    except NativeUnavailable as e:
        return False, str(e)


def _reset_for_tests() -> None:
    global _lib, _info
    with _lock:
        _lib, _info = None, {}
