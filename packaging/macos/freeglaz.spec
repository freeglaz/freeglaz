# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec — freeglaz macOS .app (Phase 1, UNSIGNED).
#
# Bundles the Python interpreter, all dependencies, the built frontend, the
# reference ICC assets and the built-in definitions (lib/z9_client/data) into a
# double-clickable .app. Two components are added only when the build is given
# them (see "Components shipped inside the app" below): the official ArgyllCMS
# tools and the chartread-fgK measurement engine. Without them, ArgyllCMS stays
# an external dependency (Homebrew, auto-detected) and external measurement has
# no engine.
#
# Build via packaging/macos/build_app.command (do not run pyinstaller by hand:
# the driver script syncs deps and builds the frontend first).
#
# The .app is unsigned. Clear the quarantine flag once after install:
#   xattr -dr com.apple.quarantine /Applications/freeglaz.app

import glob
import importlib.util
import os
import re
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

# SPECPATH is the directory of this spec (packaging/macos). Repo root is 2 up.
ROOT = Path(SPECPATH).resolve().parents[1]

# Single source of truth for the version: read it from pyproject.toml so the
# .app's CFBundle version never drifts from the project version on a release.
with open(ROOT / "pyproject.toml", "rb") as _f:
    VERSION = tomllib.load(_f)["project"]["version"]
# The CFBundle versions must be period-separated integers: a PEP 440
# pre-release (0.1.17rc1) keeps only its release part (0.1.17). A final
# version (0.1.16) is unchanged. The full version stays in the app itself
# (webapp/backend/version.py → Settings "About") and in the .dmg name.
BUNDLE_VERSION = re.match(r"\d+(?:\.\d+)*", VERSION).group(0)

# Locate pyvips_binary's SELF-CONTAINED libvips (only /usr/lib + system-
# framework deps). We bundle this one and load it in ABI mode; see
# rthook_libvips.py for why _libvips (API mode) is excluded instead.
# Resolve via pyvips' own location (find_spec does not import/init libvips):
# pyvips_binary.dylibs sits next to the pyvips package in site-packages, which
# is robust across uv's layered build environments (sysconfig points at the
# ephemeral overlay, not the project venv where the sidecar lives).
_pyvips_spec = importlib.util.find_spec("pyvips")
if _pyvips_spec is None or not _pyvips_spec.origin:
    raise SystemExit("pyvips not importable — run `uv sync --extra desktop` first.")
_SITE = Path(_pyvips_spec.origin).resolve().parent.parent  # .../site-packages
_LIBVIPS = glob.glob(str(_SITE / "pyvips_binary.dylibs" / "libvips.*.dylib"))
if not _LIBVIPS:
    raise SystemExit(
        "libvips sidecar not found under %s/pyvips_binary.dylibs — "
        "is pyvips installed with the [binary] extra?" % _SITE
    )

# ── Data files (resolved at runtime relative to the source tree) ──────────
# The backend serves webapp/frontend/dist and reads lib/z9_client/assets via
# Path(__file__)-relative lookups, which resolve inside the bundle when the
# same relative layout is preserved here.
datas = [
    (str(ROOT / "webapp" / "frontend" / "dist"), "webapp/frontend/dist"),
    (str(ROOT / "lib" / "z9_client" / "assets"), "lib/z9_client/assets"),
    # Built-in definitions read at runtime: the profiling strategies (one and two
    # passes) and the colprof presets. Without them both lists are empty.
    (str(ROOT / "lib" / "z9_client" / "data"), "lib/z9_client/data"),
    (str(ROOT / "webapp" / "icons"), "webapp/icons"),
]
# Bundle the self-contained libvips at the support-dir root (Contents/Frameworks,
# i.e. sys._MEIPASS). The runtime hook adds that dir to DYLD_LIBRARY_PATH so
# pyvips' ABI-mode dlopen("libvips.42.dylib") resolves it.
binaries = [(_LIBVIPS[0], ".")]

# Native kernel of the PCL3GUI error diffusion, built by build_app.command
# (lib/z9_client/native/build.py). Required: without it the method would be unavailable.
# lib/z9_client/native/__init__.py looks for it next to itself, i.e. in lib/z9_client/native.
_FGQ = ROOT / "lib" / "z9_client" / "native" / "libfgquant.dylib"
if not _FGQ.is_file():
    raise SystemExit("lib/z9_client/native/libfgquant.dylib missing: run "
                     "python3 lib/z9_client/native/build.py (build_app.command does it)")
binaries += [(str(_FGQ), "lib/z9_client/native")]
hiddenimports = []

# ── Components shipped inside the app (release builds) ────────────────────
# Each one is given by build_app.command through an environment variable, and
# checked here: a variable that is set but points at an incomplete component
# stops the build (never a half-filled bundle).
#
# FREEGLAZ_BUNDLE_ARGYLL: the OFFICIAL ArgyllCMS macOS arm64 binary archive,
#   extracted (its Argyll_V3.5.0/ folder: bin/, ref/, License.txt). The tools
#   freeglaz runs go to <_MEIPASS>/argyll/bin as code (signed with the bundle),
#   ref/ and the licence next to them; entry.py points FREEGLAZ_ARGYLL_ROOT at
#   <_MEIPASS>/argyll. Its corresponding source is the official source zip,
#   carried in the chartread-fgK source archive (ARGYLL_SOURCE.txt says so).
# FREEGLAZ_BUNDLE_FGK: a folder with chartread-fgK (signed alone, before the
#   bundle), chartread-fgK.manifest.json written after that signature, and
#   source/ (the Corresponding Source archive). engine.py looks for the engine
#   at <_MEIPASS>/chartread-fgK/; it is approved only when its sha256 is listed
#   in TRUSTED_BUILDS (lib/z9_client/chartread_fgk/engine.py).
ARGYLL_TOOLS = ("targen", "colprof", "spec2cie", "profcheck", "printtarg",
                "collink", "cctiff", "tiffgamut", "xicclu", "iccdump")
_argyll = os.environ.get("FREEGLAZ_BUNDLE_ARGYLL")
if _argyll:
    _argyll = Path(_argyll).resolve()
    _missing = [t for t in ARGYLL_TOOLS if not (_argyll / "bin" / t).is_file()]
    if _missing or not any((_argyll / "ref").glob("*.cht")) \
            or not (_argyll / "License.txt").is_file():
        raise SystemExit("FREEGLAZ_BUNDLE_ARGYLL=%s is not an ArgyllCMS binary "
                         "archive (missing: %s)" % (_argyll, _missing or "ref/ or License.txt"))
    binaries += [(str(_argyll / "bin" / t), "argyll/bin") for t in ARGYLL_TOOLS]
    datas += [(str(_argyll / "ref"), "argyll/ref"),
              (str(_argyll / "License.txt"), "argyll"),
              (str(Path(SPECPATH) / "ARGYLL_SOURCE.txt"), "argyll")]

_fgk = os.environ.get("FREEGLAZ_BUNDLE_FGK")
if _fgk:
    _fgk = Path(_fgk).resolve()
    _need = [_fgk / "chartread-fgK", _fgk / "chartread-fgK.manifest.json"]
    if not all(p.is_file() for p in _need) or not any((_fgk / "source").glob("*.tar.gz")):
        raise SystemExit("FREEGLAZ_BUNDLE_FGK=%s must hold chartread-fgK, "
                         "chartread-fgK.manifest.json and source/*.tar.gz" % _fgk)
    binaries += [(str(_fgk / "chartread-fgK"), "chartread-fgK")]
    datas += [(str(_fgk / "chartread-fgK.manifest.json"), "chartread-fgK"),
              (str(_fgk / "source"), "chartread-fgK/source")]

# Native/data-heavy or lazily-imported packages: collect libs + data + submodules.
# skimage → lazy submodule loading defeats static analysis without this.
for pkg in ("pyvips", "pikepdf", "pypdfium2", "skimage"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# uvicorn[standard]: the loop/protocol backends are imported by string.
hiddenimports += collect_submodules("uvicorn")
hiddenimports += [
    "httptools",
    "websockets",
    "multipart",           # python-multipart, imported as `multipart`
    "sse_starlette",
    "lxml._elementpath",
    "tifffile",
]

# pywebview cocoa backend + PyObjC frameworks it dlopens.
hiddenimports += collect_submodules("webview")
hiddenimports += [
    "objc",
    "Foundation",
    "AppKit",
    "WebKit",
    "Quartz",
    "Security",
]

a = Analysis(
    [str(Path(SPECPATH) / "entry.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(Path(SPECPATH) / "rthook_libvips.py")],
    # _libvips = pyvips' API extension. Excluded on purpose: on a machine with
    # Homebrew vips it links to the Homebrew libvips tree (fragile pango/
    # harfbuzz symbols once bundled). Excluding it forces pyvips into ABI mode
    # against the self-contained libvips we bundle instead.
    excludes=["_libvips", "tkinter", "pytest", "matplotlib"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="freeglaz",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # windowed app (no terminal)
    disable_windowed_traceback=False,
    argv_emulation=False,   # we pass [] explicitly; no drag-and-drop needed
    target_arch=None,       # native arch of the build machine
    codesign_identity=None, # unsigned (Phase 1)
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="freeglaz",
)

app = BUNDLE(
    coll,
    name="freeglaz.app",
    icon=str(ROOT / "webapp" / "icons" / "freeglaz.icns"),
    bundle_identifier="org.freeglaz.app",
    info_plist={
        "CFBundleName": "freeglaz",
        "CFBundleDisplayName": "freeglaz",
        "CFBundleShortVersionString": BUNDLE_VERSION,
        "CFBundleVersion": BUNDLE_VERSION,
        "NSHighResolutionCapable": True,
        # Real floor of the bundled wheels (scipy/numpy/pikepdf ship macOS 14
        # binaries). build_app.command fails the build if any Mach-O in the
        # bundle requires a newer macOS than this value.
        "LSMinimumSystemVersion": "14.0",
        # Single-window utility: no Dock-less agent, keep it a normal app.
        "LSApplicationCategoryType": "public.app-category.graphics-design",
        # Accept a TIFF dropped on the Dock icon (or "Open With"). TIFF only,
        # matching the web app's upload gate. The desktop layer receives the
        # kAEOpenDocuments event and loads the file (see webapp/desktop.py).
        "CFBundleDocumentTypes": [
            {
                "CFBundleTypeName": "TIFF image",
                "CFBundleTypeRole": "Viewer",
                "LSHandlerRank": "Alternate",
                "LSItemContentTypes": ["public.tiff"],
            }
        ],
    },
)
