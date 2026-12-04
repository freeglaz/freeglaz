#!/usr/bin/env python3
# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""check_app_convert.py - conversion tracking and cancellation in a RUNNING packaged freeglaz.

    check_app_convert.py --base URL --app-pid PID --work-dir DIR --source-icc ICC
                         --resident ICC --paper-id ID [--printer-log LOG] --out OUT.json

The app's printer is the stand-in of fake_z9.py (no real printer, nothing printed); ICC is
the resident profile it serves. Through the app's own API (the routes of the Convert tab),
with the ArgyllCMS tools of the package, on a 16-bit RGB TIFF tagged with SOURCE ICC:

1. a conversion runs to its end: its steps followed, its measured progress, the converted
   TIFF complete (same pixels count and layout, tagged with the resident) and read by the app;
2. a conversion cancelled while collink runs: the job ends ``cancelled``, collink and its
   process group are gone, nothing is published, no temporary file is left, the source is
   intact;
3. a conversion cancelled while cctiff writes the TIFF: the test holds cctiff (SIGSTOP) as soon
   as its partial TIFF exists, so the cancel lands during its run whatever the machine's speed;
   the app stops the tool and the job ends ``cancelled``, nothing published, no partial file,
   no temporary file, the source intact. Which signal ends the held tool is recorded: macOS ends
   a suspended process on SIGTERM; Linux leaves it suspended, so the app's SIGKILL after its
   3 s grace does it there;
4. a new conversion after the cancellations runs to its end, with the same bytes as the first.

DIR is the app's working directory (uploads, tmp); --extra-tmp names another temporary folder
the app could use (its TMPDIR), checked as well. Processes are read with ps: the tools are
descendants of PID. This checks the packaged backend, not the native window. Python >= 3.9,
standard library only. Exit 0 when every required check passed."""
import argparse
import hashlib
import http.client
import json
import os
import signal
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from array import array

ap = argparse.ArgumentParser()
ap.add_argument("--base", required=True)
ap.add_argument("--app-pid", type=int, required=True)
ap.add_argument("--work-dir", required=True)
ap.add_argument("--source-icc", required=True)
ap.add_argument("--resident", required=True)
ap.add_argument("--paper-id", required=True)
ap.add_argument("--printer-log")
ap.add_argument("--extra-tmp", action="append", default=[],
                help="another temporary folder the app could use (TMPDIR): no conversion folder may stay there")
ap.add_argument("--width", type=int, default=8000)
ap.add_argument("--height", type=int, default=6000)
ap.add_argument("--scratch", default=None, help="folder for the test TIFFs (default: next to OUT)")
ap.add_argument("--out", required=True)
A = ap.parse_args()
BASE = A.base.rstrip("/")
WORK = os.path.abspath(A.work_dir)
UPLOADS, TMP = os.path.join(WORK, "uploads"), os.path.join(WORK, "tmp")
SCRATCH = A.scratch or os.path.join(os.path.dirname(os.path.abspath(A.out)), "convert_check")
os.makedirs(SCRATCH, exist_ok=True)
RESIDENT = open(A.resident, "rb").read()
TOOLS = ("collink", "cctiff", "tiffgamut", "xicclu")
JOB = {"gamut_intent": "relative", "quality": "h", "gloss_enhancer": "FULLPAGE",
       "image_aware": False, "dest_viewcond": "default"}
checks, runs = [], {}
T0 = time.monotonic()


def now():
    return round(time.monotonic() - T0, 3)


def check(name, ok, got=None, required=True):
    checks.append({"check": name, "ok": bool(ok), "required": required, "got": got})
    print(("ok   " if ok else ("FAIL " if required else "warn ")) + name
          + ("" if ok else "  got=%s" % json.dumps(got, ensure_ascii=False, default=str)[:400]))
    sys.stdout.flush()


# ----------------------------------------------------------------------------- HTTP

def call(method, path, body=None, timeout=60):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - loopback
            raw, status = r.read(), r.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    try:
        return status, json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return status, raw[:500].decode("utf-8", "replace")


def download(path, dest):
    with urllib.request.urlopen(BASE + path, timeout=300) as r, open(dest, "wb") as f:  # noqa: S310
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
        return r.status


def upload(path, name):
    """POST /api/files, multipart, streamed from disk."""
    boundary = uuid.uuid4().hex
    head = ('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\n'
            "Content-Type: image/tiff\r\n\r\n" % (boundary, name)).encode()
    tail = ("\r\n--%s--\r\n" % boundary).encode()
    u = urllib.parse.urlsplit(BASE)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=300)
    conn.putrequest("POST", "/api/files")
    conn.putheader("Content-Type", "multipart/form-data; boundary=" + boundary)
    conn.putheader("Content-Length", str(len(head) + os.path.getsize(path) + len(tail)))
    conn.endheaders()
    conn.send(head)
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            conn.send(chunk)
    conn.send(tail)
    r = conn.getresponse()
    raw = r.read()
    conn.close()
    return r.status, json.loads(raw.decode("utf-8", "replace"))


# ----------------------------------------------------------------------------- TIFF

def write_tiff(path, w, h, icc):
    """Baseline little-endian TIFF, RGB 16 bits, uncompressed, 300 ppi, ICC embedded. Saturated
    hues across, lightness down: colours beyond the destination's gamut."""
    rows = []
    for k in range(256):
        y = k / 255.0
        row = array("H")
        for x in range(w):
            t = (x % 1500) / 1500.0 * 6.0
            i, f = int(t), t - int(t)
            rgb = [(1, f, 0), (1 - f, 1, 0), (0, 1, f), (0, 1 - f, 1), (f, 0, 1), (1, 0, 1 - f)][i % 6]
            row.extend(int(65535 * min(1.0, max(0.0, c * (1 - 0.6 * y) + 0.25 * y * (x / w)))) for c in rgb)
        if sys.byteorder != "little":
            row.byteswap()
        rows.append(row.tobytes())
    rps = 16
    strips = [(r0, min(rps, h - r0)) for r0 in range(0, h, rps)]
    n = len(strips)
    entries = 14
    ifd_size = 2 + entries * 12 + 4
    off = 8 + ifd_size
    bps_off, xres_off, yres_off = off, off + 6, off + 14
    so_off = off + 22
    sbc_off = so_off + 4 * n
    icc_off = sbc_off + 4 * n
    data_off = icc_off + len(icc) + (len(icc) & 1)
    row_bytes = w * 6
    tags = [(256, 4, 1, w), (257, 4, 1, h), (258, 3, 3, bps_off), (259, 3, 1, 1), (262, 3, 1, 2),
            (273, 4, n, so_off), (277, 3, 1, 3), (278, 4, 1, rps), (279, 4, n, sbc_off),
            (282, 5, 1, xres_off), (283, 5, 1, yres_off), (284, 3, 1, 1), (296, 3, 1, 2),
            (34675, 7, len(icc), icc_off)]
    with open(path, "wb") as f:
        f.write(b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", entries))
        for tag, typ, cnt, val in tags:
            f.write(struct.pack("<HHI", tag, typ, cnt)
                    + (struct.pack("<HH", val, 0) if typ == 3 and cnt == 1 else struct.pack("<I", val)))
        f.write(struct.pack("<I", 0))
        f.write(struct.pack("<3H", 16, 16, 16) + struct.pack("<2I", 300, 1) * 2)
        pos = data_off
        offs, counts = [], []
        for _r0, nr in strips:
            offs.append(pos)
            counts.append(nr * row_bytes)
            pos += nr * row_bytes
        f.write(struct.pack("<%dI" % n, *offs) + struct.pack("<%dI" % n, *counts))
        f.write(icc + (b"\x00" if len(icc) & 1 else b""))
        assert f.tell() == data_off
        for y in range(h):
            f.write(rows[(y * 256) // h])


def read_tiff(path):
    """Layout of the first page: size, samples, bits, compression, pixel bytes, ICC."""
    with open(path, "rb") as f:
        bo = {b"II": "<", b"MM": ">"}[f.read(2)]
        magic, ifd = struct.unpack(bo + "HI", f.read(6))
        f.seek(ifd)
        (count,) = struct.unpack(bo + "H", f.read(2))
        sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 16: 8}
        tags = {}
        for _ in range(count):
            tag, typ, cnt = struct.unpack(bo + "HHI", f.read(8))
            raw = f.read(4)
            nbytes = sizes.get(typ, 1) * cnt
            if nbytes > 4:
                here = f.tell()
                f.seek(struct.unpack(bo + "I", raw)[0])
                raw = f.read(nbytes)
                f.seek(here)
            if typ == 3:
                tags[tag] = list(struct.unpack(bo + "%dH" % cnt, raw[:2 * cnt]))
            elif typ == 4:
                tags[tag] = list(struct.unpack(bo + "%dI" % cnt, raw[:4 * cnt]))
            else:
                tags[tag] = raw[:nbytes]
    one = lambda t: tags.get(t, [None])[0]  # noqa: E731
    return {"width": one(256), "height": one(257), "bits": tags.get(258), "compression": one(259),
            "photometric": one(262), "samples": one(277), "pixel_bytes": sum(tags.get(279, [])),
            "strip_end": max(o + c for o, c in zip(tags.get(273, []), tags.get(279, []))) if 273 in tags else None,
            "icc_sha256": hashlib.sha256(tags[34675]).hexdigest() if 34675 in tags else None,
            "size": os.path.getsize(path)}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ----------------------------------------------------------------------------- processes

def procs():
    out = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "pgid=", "-o", "stat=", "-o", "comm="],
                         capture_output=True, text=True, check=True).stdout
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) == 5:
            rows.append({"pid": int(parts[0]), "ppid": int(parts[1]), "pgid": int(parts[2]),
                         "stat": parts[3], "name": os.path.basename(parts[4].strip())})
    return rows


def descendants(rows, root):
    kids, seen, todo = {}, [], [root]
    for r in rows:
        kids.setdefault(r["ppid"], []).append(r)
    while todo:
        for r in kids.get(todo.pop(), []):
            seen.append(r)
            todo.append(r["pid"])
    return seen


def tools_running():
    return [r for r in descendants(procs(), A.app_pid) if r["name"] in TOOLS]


# ----------------------------------------------------------------------------- files

def listing(d):
    return sorted(os.listdir(d)) if os.path.isdir(d) else []


def partials():
    found = []
    for top, _dirs, files in os.walk(WORK):
        found += [os.path.join(top, n) for n in files if n.startswith(".converting_")]
    return found


def convert_temps():
    return [os.path.join(d, n) for d in [TMP] + A.extra_tmp for n in listing(d) if n.startswith("freeglaz_convert_")]


class Watch(threading.Thread):
    """Reads the processes again and again while a job runs: the ArgyllCMS tools under the app,
    when first seen. With ``hold``, suspends that tool (SIGSTOP) once its partial output file
    exists, so a cancel lands while it runs, however fast the machine."""

    def __init__(self, hold=None):
        super().__init__(daemon=True)
        self.hold, self.seen, self.held, self.error = hold, {}, None, None
        self.done = threading.Event()

    def _hold(self, r):
        for _ in range(400):
            os.kill(r["pid"], signal.SIGSTOP)
            if partials():
                self.held = dict(r, t=now(), partial=[(os.path.basename(p), os.path.getsize(p)) for p in partials()])
                return
            os.kill(r["pid"], signal.SIGCONT)
            time.sleep(0.002)
        self.error = "no partial file while %s ran" % r["name"]

    def run(self):
        try:
            while not self.done.is_set():
                for r in tools_running():
                    if r["name"] not in self.seen:
                        self.seen[r["name"]] = dict(r, t=now())
                    if self.hold == r["name"] and self.held is None and self.error is None:
                        self._hold(r)
                time.sleep(0.003)
        except Exception as e:  # noqa: BLE001 - reported by the check that needs it
            self.error = repr(e)


# ----------------------------------------------------------------------------- jobs

def start_job(file_id):
    st, job = call("POST", "/api/convert/jobs", dict(JOB, file_id=file_id))
    return st, job


def follow(job_id, timeout, on_poll=None, every=0.02):
    """Poll the job until it ends; record every change of status, step or fraction."""
    seen, last, end = [], None, time.monotonic() + timeout
    while time.monotonic() < end:
        st, j = call("GET", "/api/convert/jobs/" + job_id)
        if st != 200:
            seen.append({"t": now(), "http": st, "body": j})
            break
        key = (j["status"], j["step"], j["fraction"])
        if key != last:
            seen.append({"t": now(), "status": j["status"], "step": j["step"], "fraction": j["fraction"],
                         "elapsed_s": j["elapsed_s"]})
            last = key
        if on_poll is not None and on_poll(j):
            on_poll = None
        if j["status"] in ("done", "error", "cancelled"):
            return j, seen
        time.sleep(every)
    return None, seen


def steps_in_order(trace, announced):
    order = [e["step"] for e in trace if e.get("step")]
    uniq = [s for i, s in enumerate(order) if i == 0 or s != order[i - 1]]
    pos = [announced.index(s) for s in uniq if s in announced]
    return uniq, all(s in announced for s in uniq) and pos == sorted(pos)


def full_run(label, src_id):
    watch = Watch()
    watch.start()
    st, job = start_job(src_id)
    if st != 202:
        watch.done.set()
        check("%s: job started (202)" % label, False, {"status": st, "body": job})
        return None
    final, trace = follow(job["job_id"], 600, every=0.05)
    watch.done.set()
    watch.join(5)
    tool_seen = watch.seen
    run = {"job": job, "final": final, "trace": trace, "tools_seen": tool_seen}
    runs[label] = run
    uniq, ordered = steps_in_order(trace, job["steps"])
    fractions = [e["fraction"] for e in trace if e.get("fraction") is not None]
    run["steps_observed"], run["measured_fractions"] = uniq, len(fractions)
    check("%s: job done" % label, final is not None and final["status"] == "done" and not final["error"],
          final and {k: final[k] for k in ("status", "error", "step")})
    check("%s: steps followed in the announced order, ending with register" % label,
          ordered and uniq[-1:] == ["register"] and "link_prepare" in uniq and "apply" in uniq,
          {"announced": job["steps"], "observed": uniq})
    check("%s: measured progress of the link table (several increasing fractions)" % label,
          len(fractions) > 1 and fractions == sorted(fractions), {"count": len(fractions), "first": fractions[:3],
                                                                   "last": fractions[-3:]})
    check("%s: collink and cctiff ran under the app, each in its own process group" % label,
          all(n in tool_seen and tool_seen[n]["pgid"] == tool_seen[n]["pid"] for n in ("collink", "cctiff")),
          tool_seen)
    if not final or final["status"] != "done":
        return None
    res = final["result"] or {}
    out = os.path.join(SCRATCH, "%s.tif" % label)
    st = download("/api/convert/jobs/%s/file" % job["job_id"], out)
    got, src = read_tiff(out), read_tiff(SRC_TIFF)
    run["output"] = dict(got, sha256=sha256(out), file_id=res.get("file_id"))
    check("%s: converted TIFF complete: same size, 3 x 16 bits, every strip in the file" % label,
          st == 200 and (got["width"], got["height"], got["samples"], got["bits"])
          == (src["width"], src["height"], 3, [16, 16, 16])
          and got["pixel_bytes"] == src["width"] * src["height"] * 6 and got["strip_end"] <= got["size"],
          {"output": got, "source": src})
    check("%s: converted TIFF tagged with the paper's resident profile" % label,
          got["icc_sha256"] == hashlib.sha256(RESIDENT).hexdigest(), got["icc_sha256"])
    stored = os.path.join(UPLOADS, res.get("file_id") or "-", "source.tif")
    check("%s: published as a stored file of its own, identical to the download" % label,
          os.path.isfile(stored) and sha256(stored) == run["output"]["sha256"], stored)
    sti, info = call("GET", "/api/files/%s/info" % res.get("file_id"))
    stp, _prev = call("GET", "/api/files/%s/preview" % res.get("file_id"), timeout=300)
    check("%s: the app reads the converted file (info and preview)" % label, sti == 200 and stp == 200,
          {"info": sti, "preview": stp, "body": info if sti != 200 else None})
    check("%s: no partial file, no temporary folder left" % label, not partials() and not convert_temps(),
          {"partials": partials(), "temps": convert_temps()})
    return run


def cancelled_checks(label, run, before_uploads, tool):
    final = run["final"]
    check("%s: job ends cancelled, without error or result" % label,
          final is not None and final["status"] == "cancelled" and not final["error"] and not final["result"],
          final and {k: final[k] for k in ("status", "error", "result", "step")})
    rows = procs()
    gone = [r for r in rows if r["pid"] == tool["pid"] or r["pgid"] == tool["pgid"]]
    left = [r for r in descendants(rows, A.app_pid) if r["name"] in TOOLS]
    run["after"] = {"tool_or_group_left": gone, "argyll_descendants_left": left}
    check("%s: %s (pid %d) and its process group gone, no ArgyllCMS process left under the app"
          % (label, tool["name"], tool["pid"]), not gone and not left, run["after"])
    st, body = call("GET", "/api/convert/jobs/%s/file" % run["job"]["job_id"])
    check("%s: no converted file offered (409)" % label, st == 409, {"status": st, "body": body})
    now_uploads = listing(UPLOADS)
    check("%s: nothing published (the job's storage folder removed)" % label,
          now_uploads == before_uploads, {"added": sorted(set(now_uploads) - set(before_uploads))})
    check("%s: no partial TIFF, no temporary folder left" % label, not partials() and not convert_temps(),
          {"partials": partials(), "temps": convert_temps(), "tmp": listing(TMP)})
    check("%s: source file intact" % label, sha256(SRC_STORED) == SRC_SHA, sha256(SRC_STORED))


def cancel_during_collink():
    label = "cancel_collink"
    before = listing(UPLOADS)
    state = {}

    def on_poll(j):
        alive = [r for r in tools_running() if r["name"] == "collink"]
        if not alive:
            return False
        state.setdefault("seen_at", now())
        measured = j["step"] == "link_table" and j["fraction"] is not None
        if not measured and now() - state["seen_at"] < 1.0:
            return False
        tool = dict(alive[0], name="collink")
        st, snap = call("POST", "/api/convert/jobs/%s/cancel" % job["job_id"])
        state.update(tool=tool, trigger="first measured percentage" if measured else "collink running 1 s",
                     cancel_at=now(), cancel_http=st, cancel_snapshot=snap,
                     alive_after_request=any(r["pid"] == tool["pid"] for r in procs()))
        return True

    st, job = start_job(SRC_ID)
    if st != 202:
        return check("%s: job started" % label, False, {"status": st, "body": job})
    final, trace = follow(job["job_id"], 60, on_poll=on_poll)
    run = runs[label] = {"job": job, "final": final, "trace": trace, "cancel": state}
    if "tool" not in state:
        return check("%s: collink seen running, cancel sent" % label, False, {"trace": trace[-5:]})
    stop = next((e["t"] for e in trace if e.get("status") == "cancelled"), None)
    state["cancel_to_cancelled_s"] = round(stop - state["cancel_at"], 3) if stop else None
    check("%s: cancel sent while collink ran (%s); the app answered cancelling" % (label, state["trigger"]),
          state["cancel_http"] == 202 and state["cancel_snapshot"].get("status") == "cancelling",
          {k: state[k] for k in ("cancel_http", "cancel_snapshot", "tool")})
    check("%s: cancelled within the SIGTERM grace (< 3 s)" % label,
          state["cancel_to_cancelled_s"] is not None and state["cancel_to_cancelled_s"] < 3.0,
          state["cancel_to_cancelled_s"])
    cancelled_checks(label, run, before, state["tool"])


def cancel_during_cctiff():
    label = "cancel_cctiff_held"
    before = listing(UPLOADS)
    state = {}
    watch = Watch(hold="cctiff")

    def on_poll(_j):
        if watch.held is None:
            return False
        tool = dict(watch.held, name="cctiff")
        state.update(tool=tool, held_at=tool["t"], partial_while_held=tool["partial"],
                     job_storage=sorted(set(listing(UPLOADS)) - set(before)),
                     held_stat=next((r["stat"] for r in procs() if r["pid"] == tool["pid"]), None))
        st, snap = call("POST", "/api/convert/jobs/%s/cancel" % job["job_id"])
        state.update(cancel_at=now(), cancel_http=st, cancel_snapshot=snap)
        return True

    watch.start()
    st, job = start_job(SRC_ID)
    if st != 202:
        watch.done.set()
        return check("%s: job started" % label, False, {"status": st, "body": job})
    try:
        final, trace = follow(job["job_id"], 60, on_poll=on_poll)
    finally:
        watch.done.set()
        watch.join(5)
        t = watch.held
        if t and any(r["pid"] == t["pid"] for r in procs()):
            os.kill(t["pid"], signal.SIGCONT)        # never leave a held process behind
    run = runs[label] = {"job": job, "final": final, "trace": trace, "cancel": state,
                         "watch": {"seen": watch.seen, "error": watch.error}}
    if "tool" not in state:
        return check("%s: cctiff seen running and held, cancel sent" % label, False,
                     {"watch": run["watch"], "trace": trace[-5:]})
    stop = next((e["t"] for e in trace if e.get("status") == "cancelled"), None)
    state["cancel_to_cancelled_s"] = round(stop - state["cancel_at"], 3) if stop else None
    check("%s: cctiff held (stat T) with its partial TIFF written, cancel sent; the app answered cancelling"
          % label, (state["held_stat"] or "").startswith("T") and state["partial_while_held"]
          and state["cancel_http"] == 202 and state["cancel_snapshot"].get("status") == "cancelling",
          {k: state.get(k) for k in ("held_stat", "partial_while_held", "cancel_http", "cancel_snapshot")})
    d = state["cancel_to_cancelled_s"]
    state["stopped_by"] = None if d is None else (
        "SIGTERM: this system ends a suspended process on SIGTERM" if d < 2.9 else "SIGKILL after the 3 s grace")
    check("%s: the held cctiff stopped by the app (SIGTERM, or SIGKILL after the 3 s grace), within 9 s" % label,
          d is not None and d < 9.0, {"seconds": d, "stopped_by": state["stopped_by"]})
    cancelled_checks(label, run, before, state["tool"])


# ----------------------------------------------------------------------------- main

st, status = None, None
for _ in range(60):
    st, status = call("GET", "/api/status")
    lp = status.get("loaded_paper") if isinstance(status, dict) else None
    if st == 200 and lp:
        break
    time.sleep(1)
lp = (status or {}).get("loaded_paper") if isinstance(status, dict) else None
check("the app reads the stand-in printer: paper %s loaded, Gloss Enhancer capability supported" % A.paper_id,
      bool(lp) and lp.get("id") == A.paper_id and lp.get("gloss_enhancer_capability") == "supported",
      lp or status)

SRC_TIFF = os.path.join(SCRATCH, "source_rgb16.tif")
t = time.monotonic()
write_tiff(SRC_TIFF, A.width, A.height, open(A.source_icc, "rb").read())
SRC_SHA = sha256(SRC_TIFF)
st, up = upload(SRC_TIFF, "Convert check source.tif")
SRC_ID = up.get("file_id") if isinstance(up, dict) else None
SRC_STORED = os.path.join(UPLOADS, SRC_ID or "-", "source.tif")
check("source uploaded (%d x %d, RGB 16 bits, %s embedded)" % (A.width, A.height, os.path.basename(A.source_icc)),
      st == 200 and SRC_ID and os.path.isfile(SRC_STORED) and sha256(SRC_STORED) == SRC_SHA,
      {"status": st, "body": up, "seconds": round(time.monotonic() - t, 1)})

if SRC_ID:
    first = full_run("full", SRC_ID)
    cancel_during_collink()
    cancel_during_cctiff()
    again = full_run("after_cancel", SRC_ID)
    if first and again:
        check("after_cancel: same bytes as the first conversion",
              first["output"]["sha256"] == again["output"]["sha256"],
              [first["output"]["sha256"], again["output"]["sha256"]])
    check("source file intact at the end", sha256(SRC_STORED) == SRC_SHA, sha256(SRC_STORED))

printer = None
if A.printer_log and os.path.isfile(A.printer_log):
    calls = [json.loads(line) for line in open(A.printer_log)]
    printer = {"requests": len(calls), "ports": sorted({c["port"] for c in calls}),
               "getProfile": [c.get("ge") for c in calls if c.get("action") == "getProfile"]}
    check("printer contacted on the stand-in's ports only; resident read with the Gloss Enhancer ON",
          set(printer["ports"]) <= {443, 8085, 8086} and printer["getProfile"]
          and set(printer["getProfile"]) == {"FULLPAGE"}, printer)

failed = [c for c in checks if c["required"] and not c["ok"]]
result = {"base": BASE, "app_pid": A.app_pid, "work_dir": WORK, "platform": sys.platform,
          "image": {"width": A.width, "height": A.height, "sha256": SRC_SHA if SRC_ID else None},
          "job": JOB, "checks": checks, "runs": runs, "printer": printer, "ok": not failed}
with open(A.out, "w") as f:
    json.dump(result, f, indent=1, ensure_ascii=False, default=str)
print("\n%d checks, %d required failed" % (len(checks), len(failed)))
sys.exit(1 if failed else 0)
