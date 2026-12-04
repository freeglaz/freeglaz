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

"""Build the native quantisation kernel (``fgquant.c``) next to this file.

Run at PACKAGING time (Flatpak manifest, macOS build script, CI) or once by a developer
running from source::

    python3 lib/z9_client/native/build.py            # -> lib/z9_client/native/libfgquant.so|.dylib
    python3 lib/z9_client/native/build.py --out DIR  # elsewhere

The application never compiles anything itself: without the library, the error-diffusion
method is reported unavailable, with the reason, and is never replaced by another one.

Only the C compiler of the platform is needed (``cc``, or ``$CC``), no Python build tool.
``-ffp-contract=off`` is required: it forbids fused multiply-adds, which would round
differently and change the output bytes from one platform to another.
"""
from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "fgquant.c"
FLAGS = ["-O2", "-std=c99", "-ffp-contract=off", "-fno-fast-math", "-fPIC", "-shared",
         "-fvisibility=hidden"]


def library_name(platform: str = sys.platform) -> str:
    if platform == "darwin":
        return "libfgquant.dylib"
    if platform == "win32":
        return "fgquant.dll"
    return "libfgquant.so"


def build(out_dir: Path = HERE, cc: str | None = None, verbose: bool = True) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / library_name()
    compiler = shlex.split(cc or os.environ.get("CC") or "cc")
    extra = ["-Wl,-install_name,@rpath/" + target.name] if sys.platform == "darwin" else []
    tmp = target.with_name(target.name + ".tmp")
    cmd = [*compiler, *FLAGS, *extra, "-o", str(tmp), str(SOURCE), "-lm"]
    if verbose:
        print(" ".join(shlex.quote(c) for c in cmd))
    subprocess.run(cmd, check=True)
    os.replace(tmp, target)
    return target


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=HERE, help="output directory (default: next to the source)")
    ap.add_argument("--cc", default=None, help="C compiler (default: $CC or cc)")
    args = ap.parse_args(argv)
    path = build(args.out, args.cc)
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
