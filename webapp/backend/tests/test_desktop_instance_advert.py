# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The desktop instance advert stays where a later launch looks for it, even after the
backend points tempfile and TMPDIR at its working storage (work_storage.setup). Found by the
macOS packaging check of 2026-12-01 (no XDG_RUNTIME_DIR there): the advert had moved into the
working storage and the check, like a second launch, could not find it."""
import importlib
import os
import tempfile

from webapp.backend.services import work_storage


def test_advert_location_survives_the_working_storage_redirection(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("TMPDIR", str(tmp_path / "user_tmp"))
    (tmp_path / "user_tmp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setenv("FREEGLAZ_WORK_DIR", str(tmp_path / "work"))
    import webapp.desktop as desktop
    desktop = importlib.reload(desktop)
    before = desktop._instance_file()
    assert before == tmp_path / "user_tmp" / "freeglaz-instance.json"
    previous = work_storage.setup()
    try:
        assert tempfile.gettempdir() != str(tmp_path / "user_tmp")      # the redirection happened
        assert desktop._instance_file() == before
        desktop._publish_instance(8765)
        assert before.is_file()
    finally:
        work_storage.restore(previous)
        before.unlink(missing_ok=True)
