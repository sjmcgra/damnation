# DAMnation -- Self-hosted Digital Asset Management
# Copyright (C) 2026 Sean McGrath (github.com/sjmcgra)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# See LICENSE for the full license text, or visit:
# https://www.gnu.org/licenses/gpl-3.0.html

"""Open DAMnation assets in a compatible macOS application."""

import argparse
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from config import DB_PATH, PROJECTS_ROOT
from dam_utils import resolve_asset_path
from fcpxml_export import load_assets, parse_asset_ids


TARGETS = {
    "garageband": {
        "app": "GarageBand",
        "suffix": ".band",
        "directory": True,
        "bundle": True,
    },
    "motion": {
        "app": "Motion",
        "suffix": ".motn",
        "directory": False,
        "bundle": True,
    },
    "photoshop": {
        "app": "Adobe Photoshop",
        "suffix": ".psd",
        "directory": False,
        "bundle": False,
    },
}


def parse_single_asset_id(value):
    """Parse one asset ID without accepting comma-separated duplicates."""
    asset_ids = parse_asset_ids(value)
    if "," in value or len(asset_ids) != 1:
        raise ValueError("Exactly one asset ID is required")
    return asset_ids[0]


def parse_open_url(value):
    """Extract one asset ID and target from a supported DAMnation URL."""
    try:
        parsed = urlsplit(value)
    except ValueError as error:
        raise ValueError(f"Invalid DAMnation URL: {error}") from error
    url_target = parsed.netloc
    if (
        parsed.scheme != "damnation"
        or not url_target.startswith("open-in-")
        or url_target.removeprefix("open-in-") not in TARGETS
        or parsed.path
        or parsed.fragment
    ):
        raise ValueError("URL must match damnation://open-in-{target}?ids=12")
    try:
        query = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
    except ValueError as error:
        raise ValueError("URL query must contain only an ids parameter") from error
    if len(query) != 1 or query[0][0] != "ids":
        raise ValueError("URL must contain exactly one ids parameter")
    return url_target.removeprefix("open-in-"), parse_single_asset_id(query[0][1])


def resolve_open_path(target, asset, projects_root=None):
    """Resolve and validate an asset for its requested application."""
    target_config = TARGETS.get(target)
    if target_config is None:
        raise ValueError(f"Unsupported open target: {target}")

    project = str(asset.get("project") or "")
    filepath = str(asset.get("filepath") or "")
    path, _ = resolve_asset_path(project, filepath, projects_root)
    if not path.exists():
        raise ValueError(f"Asset {asset.get('id', '?')} ({project}/{filepath}): file is missing")
    if Path(filepath).suffix.lower() != target_config["suffix"]:
        raise ValueError(
            f"Asset {asset.get('id', '?')} ({filepath}): expected {target_config['suffix']} file"
        )
    if target_config["bundle"] and not asset.get("is_bundle"):
        raise ValueError(f"Asset {asset.get('id', '?')} ({filepath}): not marked as a bundle")
    if target_config["directory"] and not path.is_dir():
        raise ValueError(f"Asset {asset.get('id', '?')} ({filepath}): expected a bundle directory")
    if not target_config["directory"] and target_config["suffix"] == ".psd" and not path.is_file():
        raise ValueError(f"Asset {asset.get('id', '?')} ({filepath}): expected a file")
    return path


def open_asset(target, asset, projects_root=None):
    """Open one validated asset in the requested macOS application."""
    path = resolve_open_path(target, asset, projects_root)
    app_name = TARGETS[target]["app"]
    subprocess.run(
        ["open", "-a", app_name, str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description="Open a DAMnation asset in a macOS application.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--ids", help="One integer asset ID")
    source.add_argument("--url", help="DAMnation open-in application URL")
    parser.add_argument("--target", choices=sorted(TARGETS), help="Application target for --ids")
    args = parser.parse_args(argv)

    if args.url is not None:
        if args.target is not None:
            parser.error("--target can only be used with --ids")
        try:
            target, asset_id = parse_open_url(args.url)
        except ValueError as error:
            parser.error(str(error))
    else:
        if args.target is None:
            parser.error("--target is required with --ids")
        try:
            asset_id = parse_single_asset_id(args.ids)
        except ValueError as error:
            parser.error(str(error))
        target = args.target

    assets = load_assets([asset_id], db_path=DB_PATH)
    if not assets:
        print(f"Error: Asset {asset_id}: no matching database record", file=sys.stderr)
        return 1

    try:
        open_asset(target, assets[0], projects_root=PROJECTS_ROOT)
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        detail = getattr(error, "stderr", None) or str(error)
        print(f"Error opening {TARGETS[target]['app']}: {detail.strip()}", file=sys.stderr)
        return 1

    print(f"Opened asset {asset_id} in {TARGETS[target]['app']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
