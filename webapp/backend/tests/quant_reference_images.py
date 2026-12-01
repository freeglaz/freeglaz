# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic 16-bit reference images of the PCL3GUI quantisation tests: they now live in
``lib/z9_client/quantize_reference.py`` (the packaged self-test runs them too). Kept as a
re-export for the tests and the laboratory scripts that import this module."""
from lib.z9_client.quantize_reference import (  # noqa: F401
    IMAGES, SHIPPED_SHA256, extremes, grey, hash32, mixed, noise, photo, promoted8, ramps,
)
