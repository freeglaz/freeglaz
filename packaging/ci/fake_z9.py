#!/usr/bin/env python3
# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""fake_z9.py - a stand-in printer on 127.0.0.1 for the conversion check of a packaged app.

    fake_z9.py --medium-list XML --paper-id ID --resident ICC --tls-cert PEM --tls-key PEM
               --log LOG --ready FILE

A Convert job reads the loaded paper and its resident profile from the printer. This
answers, on the ports the app uses for a Z9 (HTTPS 443 for the REST status, HTTP 8085 for
the paper SOAP service, 8086 refused), just what that needs: identification, a 24in roll
of ``ID`` loaded, the paper list (``XML``: a recorded getMediumList answer, which says
whether the paper takes the Gloss Enhancer) and ``ICC`` as the resident profile for any
Gloss Enhancer state. Everything else is answered 404 or with a SOAP fault. Nothing
listens on 9100: no print can be received. Every request is logged in LOG; FILE is
written once the three ports listen. Python >= 3.9, standard library only."""
import argparse
import base64
import json
import os
import re
import signal
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ap = argparse.ArgumentParser()
ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("--medium-list", required=True)
ap.add_argument("--paper-id", required=True)
ap.add_argument("--resident", required=True)
ap.add_argument("--tls-cert", required=True)
ap.add_argument("--tls-key", required=True)
ap.add_argument("--log", required=True)
ap.add_argument("--ready", required=True)
A = ap.parse_args()

MEDIUM_LIST = open(A.medium_list, "rb").read()
RESIDENT = open(A.resident, "rb").read()
PAPER = A.paper_id
_name = re.search(rb"<EngineOperations:MediumId >" + PAPER.encode() + rb"</EngineOperations:MediumId>"
                  rb".*?<EngineOperations:Name >([^<]*)</EngineOperations:Name>", MEDIUM_LIST, re.S)
PAPER_NAME = _name.group(1).decode("utf-8") if _name else "Test paper"
_log_lock = threading.Lock()

PI = "/LFPWebServices/PI"
REST = {
    PI + "/Identification.xml": ("text/xml", (
        '<?xml version="1.0" encoding="UTF-8"?><Identification><Fields>'
        "<ModelName>HP DesignJet Z9 24in</ModelName><ModelNumber>CI-FAKE</ModelNumber>"
        "<SerialNumber>CIFAKE0000</SerialNumber><FwReleaseName>ci-fake</FwReleaseName>"
        "<PrinterName>freeglaz CI stand-in printer</PrinterName></Fields></Identification>")),
    PI + "/MediaSystem.json": ("application/json", json.dumps({"MediaSystem": {"DrawerCollection": {"Drawer": [
        {"Id": 1, "InputDeviceCollection": {"Roll": {
            "IdForPrinting": "ROLL", "IdForUI": "Roll",
            "LoadedMediaCollection": {"LoadedMedia": {
                "MediaTypeID": PAPER,
                "Width": {"Value": 609.6, "Unit": "mm"},
                "RemainingLength": {"Value": 30000, "Unit": "mm"}}}}}}]}}})),
    PI + "/InkSystem.json": ("application/json", json.dumps({"InkSystem": {}})),
    PI + "/DeviceStatus.json": ("application/json", json.dumps(
        {"DeviceStatus": {"StatusOverview": {"MostRelevantStatus": "Ready"}}})),
    PI + "/Paper/List": ("text/xml", (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<piws:PaperList xmlns:piws="http://www.hp.com/schemas/piws/v2_0"><piws:List><piws:Paper>'
        "<piws:Id>%s</piws:Id><piws:CategoryId>CUSTOM</piws:CategoryId><piws:Revision>4.1.3</piws:Revision>"
        "<piws:IsVisible>true</piws:IsVisible><piws:IsFactory>false</piws:IsFactory>"
        "<piws:IsProtected>false</piws:IsProtected><piws:Localizations><piws:Localization>"
        "<piws:ISOCode>en_US</piws:ISOCode><piws:Value>%s</piws:Value></piws:Localization>"
        "</piws:Localizations></piws:Paper></piws:List></piws:PaperList>") % (PAPER, PAPER_NAME)),
}

ENVELOPE = ('<SOAP-ENV:Envelope xmlns="http://www.bpo.hp.com/PaperManagement" '
            'xmlns:SOAP-ENV="http://schemas.xmlsoap.org/soap/envelope/"><SOAP-ENV:Body>%s'
            "</SOAP-ENV:Body></SOAP-ENV:Envelope>")
FAULT = ENVELOPE % ("<SOAP-ENV:Fault><faultcode>SOAP-ENV:Client</faultcode>"
                    "<faultstring>not served by the CI stand-in printer</faultstring></SOAP-ENV:Fault>")


def log(entry):
    entry["t"] = round(time.time(), 3)
    with _log_lock, open(A.log, "a") as f:
        f.write(json.dumps(entry) + "\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "freeglaz-ci-stand-in"

    def log_message(self, *_a):          # the JSON log replaces the default one
        pass

    def _send(self, status, ctype, body):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        port = self.server.server_address[1]
        hit = REST.get(self.path.split("?", 1)[0]) if port == 443 else None
        log({"port": port, "method": "GET", "path": self.path, "status": 200 if hit else 404})
        if hit:
            self._send(200, hit[0], hit[1])
        else:
            self._send(404, "text/plain", "not served by the CI stand-in printer")

    def do_POST(self):
        port = self.server.server_address[1]
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        action = (self.headers.get("SOAPAction") or "").strip('"').rsplit("/", 1)[-1]
        entry = {"port": port, "method": "POST", "path": self.path, "action": action}
        if port == 8085 and action == "getMediumList":
            entry["status"] = 200
            log(entry)
            return self._send(200, "text/xml; charset=utf-8", MEDIUM_LIST)
        if port == 8085 and action == "getProfile":
            m = re.search(rb"<PM:MediumId>([^<]*)</PM:MediumId>", body)
            ge = re.search(rb"<EngineOperations:GlossEnhancer>([^<]*)<", body)
            entry.update(medium=m.group(1).decode() if m else None, ge=ge.group(1).decode() if ge else None)
            if m and m.group(1).decode() == PAPER:
                entry["status"] = 200
                log(entry)
                return self._send(200, "text/xml; charset=utf-8", ENVELOPE % (
                    '<GET-PROFILE-RESPONSE outcome="OK"><ProfileContents >%s</ProfileContents>'
                    "</GET-PROFILE-RESPONSE>" % base64.b64encode(RESIDENT).decode("ascii")))
        entry["status"] = 500
        log(entry)
        self._send(500, "text/xml; charset=utf-8", FAULT)


def serve(port, tls):
    srv = ThreadingHTTPServer((A.host, port), Handler)
    srv.daemon_threads = True
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(A.tls_cert, A.tls_key)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


try:
    servers = [serve(443, True), serve(8085, False), serve(8086, False)]
except PermissionError as e:             # a privileged port this user may not open
    print("fake_z9: %s" % e, file=sys.stderr)
    sys.exit(77)
with open(A.ready, "w") as f:
    json.dump({"pid": os.getpid(), "ports": [443, 8085, 8086], "paper": PAPER, "paper_name": PAPER_NAME,
               "resident_bytes": len(RESIDENT)}, f)
print("fake_z9: listening on %s:443 (TLS), 8085, 8086; paper %s (%s)" % (A.host, PAPER, PAPER_NAME))
stop = threading.Event()
signal.signal(signal.SIGTERM, lambda *_a: stop.set())
signal.signal(signal.SIGINT, lambda *_a: stop.set())
stop.wait()
print("fake_z9: stopped")
sys.stdout.flush()
os._exit(0)                              # the serving threads are daemons: nothing to wait for
