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

"""Workaround for a DesignJet Z9 firmware defect: after a print in a SOL session, the
next job crashes the printer (system error 8179) until it restarts.

One SOL print is enough, whether the measurement then succeeds or not. The Z9 Pro does
not have the defect: it prints normally after a coupled measurement. This module holds
what the workaround needs from the printer, and nothing about SOL:

- ``applies(family)``: the Z9 only;
- ``read_boot_number(client)``: which power-up the printer is in
  (``events.power_up_number``), None when it cannot be read;
- ``power_cycle(client)``: remote restart (LEDM ``PUT /ProductActions/PowerCycle``,
  administrator account), ready again after about 3 min 30.

Remove this module, its service, its routes and its panel when the firmware is fixed.
"""
from __future__ import annotations

import logging
from typing import Optional

import requests

from . import printer_model
from .events import power_up_number
from .exceptions import Z9AuthError, Z9ConnectionError, Z9Error, Z9RESTError
from .rest import make_z9_session

logger = logging.getLogger(__name__)

POWER_CYCLE_PATH = "/ProductActions/PowerCycle"
POWER_CYCLE_BODY = ('<?xml version="1.0" encoding="UTF-8"?>'
                    '<prdact:PowerCycle xmlns:prdact='
                    '"http://www.hp.com/schemas/imaging/con/ledm/prdact/2011/03/30">'
                    'true</prdact:PowerCycle>')
POWER_CYCLE_TIMEOUT_S = 20


def applies(family: Optional[str]) -> bool:
    """True for the family that has the defect: the DesignJet Z9."""
    return family == printer_model.FAMILY_Z9


def read_boot_number(client) -> Optional[int]:
    """Power-up number of the printer behind ``client``, or None when it cannot be
    read (unreachable, refused, no power-up event). Never raises for the printer."""
    try:
        return power_up_number(client.events.event_table())
    except (Z9Error, ValueError) as e:      # ValueError: unparsable XML
        logger.info("boot number unreadable: %s", e)
        return None


def power_cycle(client, *, timeout: float = POWER_CYCLE_TIMEOUT_S) -> int:
    """Ask the printer to restart. Returns the HTTP status (202 when accepted).

    :raises Z9AuthError: no administrator password, or the printer refused it
    :raises Z9ConnectionError: unreachable
    :raises Z9RESTError: any other refusal
    """
    pwd = getattr(client, "admin_pwd", None)
    if not pwd:
        raise Z9AuthError("restarting the printer needs its administrator password")
    url = f"https://{client.host}{POWER_CYCLE_PATH}"
    try:
        r = make_z9_session().put(url, data=POWER_CYCLE_BODY.encode("utf-8"),
                                  headers={"Content-Type": "text/xml"},
                                  auth=("admin", pwd), timeout=timeout)
    except requests.exceptions.ConnectTimeout:
        raise Z9ConnectionError(f"Timeout connecting to {client.host}")
    except requests.exceptions.RequestException as e:
        raise Z9ConnectionError(f"Cannot reach {client.host}: {e}")
    if r.status_code == 401:
        raise Z9AuthError("the printer refused its administrator password")
    if r.status_code >= 300:
        raise Z9RESTError(r.status_code, url, r.text)
    return r.status_code
