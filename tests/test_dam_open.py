# DAMnation -- Self-hosted Digital Asset Management
# Copyright (C) 2026 Sean McGrath (github.com/sjmcgra)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

from unittest.mock import Mock

import pytest

import dam_open


def test_parse_open_url_accepts_supported_target_and_one_id():
    assert dam_open.parse_open_url(
        "damnation://open-in-garageband?ids=12"
    ) == ("garageband", 12)
    assert dam_open.parse_open_url(
        "damnation://open-in-motion?ids=15"
    ) == ("motion", 15)
    assert dam_open.parse_open_url(
        "damnation://open-in-photoshop?ids=40"
    ) == ("photoshop", 40)


@pytest.mark.parametrize(
    "url",
    [
        "https://open-in-photoshop?ids=1",
        "damnation://open-in-other?ids=1",
        "damnation://open-in-photoshop?ids=1&extra=2",
        "damnation://open-in-photoshop?ids=1,2",
        "damnation://open-in-photoshop?ids=1,1",
        "damnation://open-in-photoshop?ids=1#fragment",
    ],
)
def test_parse_open_url_rejects_invalid_urls(url):
    with pytest.raises(ValueError):
        dam_open.parse_open_url(url)


def test_resolve_open_path_validates_bundle_and_file_types(tmp_path):
    assets_root = tmp_path / "projects" / "demo" / "assets"
    band_path = assets_root / "project.band"
    band_path.mkdir(parents=True)
    psd_path = assets_root / "art.psd"
    psd_path.write_bytes(b"psd")
    png_path = assets_root / "art.png"
    png_path.write_bytes(b"png")

    assert dam_open.resolve_open_path(
        "garageband",
        {
            "id": 1,
            "project": "demo",
            "filepath": "project.band",
            "is_bundle": 1,
        },
        tmp_path / "projects",
    ) == band_path
    assert dam_open.resolve_open_path(
        "photoshop",
        {"id": 2, "project": "demo", "filepath": "art.psd"},
        tmp_path / "projects",
    ) == psd_path

    with pytest.raises(ValueError, match="expected .psd file"):
        dam_open.resolve_open_path(
            "photoshop",
            {"id": 3, "project": "demo", "filepath": "art.png"},
            tmp_path / "projects",
        )


def test_open_asset_uses_macos_application_argument(tmp_path, monkeypatch):
    psd_path = tmp_path / "projects" / "demo" / "assets" / "art.psd"
    psd_path.parent.mkdir(parents=True)
    psd_path.write_bytes(b"psd")
    open_process = Mock(return_value=None)
    monkeypatch.setattr(dam_open.subprocess, "run", open_process)

    dam_open.open_asset(
        "photoshop",
        {"id": 2, "project": "demo", "filepath": "art.psd"},
        tmp_path / "projects",
    )

    open_process.assert_called_once_with(
        ["open", "-a", "Adobe Photoshop", str(psd_path)],
        check=True,
        capture_output=True,
        text=True,
    )


def test_cli_url_opens_one_asset(tmp_path, monkeypatch, capsys):
    asset = {"id": 12, "project": "demo", "filepath": "project.motn", "is_bundle": 1}
    monkeypatch.setattr(dam_open, "load_assets", lambda asset_ids, db_path=None: [asset])
    opened = {}

    def fake_open(target, selected_asset, projects_root=None):
        opened["target"] = target
        opened["asset"] = selected_asset

    monkeypatch.setattr(dam_open, "open_asset", fake_open)

    result = dam_open.main(["--url", "damnation://open-in-motion?ids=12"])

    assert result == 0
    assert opened == {"target": "motion", "asset": asset}
    assert "Opened asset 12 in Motion" in capsys.readouterr().out
