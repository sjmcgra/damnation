# DAMnation

DAMnation is a self-hosted digital asset management system for media projects tracked with Git and DVC. It provides a searchable web UI for browsing, previewing, and downloading assets, with Git and DVC version history.

## What's new in v26.3

- Custom review statuses, favorites, and bulk tag/status editing. Tag edits are preserved when assets are re-indexed.
- DVC version history for assets, with restore-in-place or restore-as-copy workflows.
- PSD thumbnail support, browser previews for ProRes video, and resolution of assets moved within a project.
- Motion and GarageBand bundle indexing and ZIP downloads.
- FCPXML auditing that can mark timeline-used assets in DAMnation, plus archive and usage tracking.
- Multi-project sync support and project initialization from an absolute path.
- AWS S3 and Backblaze B2 storage support, plus uploads of image references to S3-compatible storage.

## What's new in v26.4

- Send selected local video, audio, and still-image assets from the web UI directly to Final Cut Pro with DAMnation tags and review ratings, or queue assets across search pages for a batch export.
- Added the optional macOS `damnation://` URL handler and host-side FCPXML exporter.

## How it works

DAMnation has two distinct sides:

```
┌─────────────────────────────────────┐     ┌──────────────────────────────────┐
│           HOST SYSTEM               │     │         DOCKER CONTAINER         │
│                                     │     │                                  │
│  dam_index.py   ← you run this      │     │  app.py  (Flask web UI)          │
│  dvc add / push ← your workflow     │     │                                  │
│  fcpxml_audit.py                    │     │  Reads: /projects  (read-only)   │
│  cleanup_duplicates.py              │     │          /dam_data/assets.db     │
│                                     │     │          /dam_data/thumbnails/   │
│  Your project files live here       │     │                                  │
│  e.g. /Volumes/CYBERMAN/Projects/   │     │  Serves: localhost:5500          │
└────────────────┬────────────────────┘     └──────────────┬───────────────────┘
                 │                                         │
                 │        Docker volume mounts             │
                 │  PROJECTS_ROOT  ──────────►  /projects  │
                 │  DB_DATA_PATH   ──────────►  /dam_data  │
                 └─────────────────────────────────────────┘
```

**The host side** is where your actual work happens: running the indexer after adding assets, issuing DVC commands, and using the CLI tools. These tools write to the shared database and thumbnail cache.

**The container side** is read-only with respect to your project files. It serves the web UI and reads whatever the host-side tools have written to the shared database. The container never needs to touch your actual project files directly.

The database (`assets.db`) and thumbnails are the shared state between the two sides, stored in `DB_DATA_PATH` on the host and mounted into the container at `/dam_data`.

## Requirements

- Patience
- Python 3.10+
- Docker and Docker Compose (for the web UI)
- DVC with S3 support: `pip install dvc[s3]`
- ffmpeg (for video thumbnails, host-side indexing)
- Git

## Setup

### 1. Configure environment

```bash
cp .env.example .env
```

Edit `.env`. The key values:

```bash
# Where your project repos live on the HOST
PROJECTS_ROOT=/Volumes/CYBERMAN/Projects

# Where the database and thumbnails are stored on the HOST
# This directory is mounted into the container at /dam_data
DB_DATA_PATH=./data

# Your GitHub org or username (used to build DVC repo URLs)
GH_ORG=your-github-username
```

See `.env.example` for all options with descriptions.

### 2. Install host-side tools

```bash
chmod +x install.sh
./install.sh
source .venv/bin/activate
```

This installs the Python dependencies into a local `.venv` for the host-side CLI tools (indexer, search, utilities). The container uses its own separate environment.
On macOS, the installer also offers to install the optional DAMnation URL handler. You can install or remove it later with `tools/macos/install_fcp_handler.sh` or `tools/macos/uninstall_fcp_handler.sh`.

If a host-side command reports a missing Python package (for example, `No module named 'PIL'`), install the dependencies into this environment with:

```bash
.venv/bin/python -m pip install -r requirements.txt
```

### 3. Start the web UI

```bash
docker compose up --build -d
```

Open http://localhost:5500 (or the port set in `WEB_PORT`).

### Updating an existing installation

After updating the checkout to v26.4, rebuild and restart the web container:

```bash
docker compose up --build -d
```

On startup, the web app checks the shared SQLite database and adds any missing schema columns and review-status table. This migration is idempotent and preserves existing asset records; do not delete `DB_DATA_PATH` or `assets.db` to upgrade. The host-side indexer also applies the asset-column migrations when it runs.

## Storage backends

DAMnation is opinionated toward S3-compatible object storage. Both AWS S3 and Backblaze B2 are supported with no extra dependencies -- they use the same `dvc[s3]` package via B2's S3-compatible API.

**AWS S3** (default):
```bash
STORAGE_PROVIDER=aws
DVC_S3_BUCKET=your-bucket
AWS_DEFAULT_REGION=us-east-1
```

**Backblaze B2** (significantly cheaper at $6/TB/month vs $23/TB for S3):
```bash
STORAGE_PROVIDER=backblaze
DVC_S3_BUCKET=your-b2-bucket
B2_ENDPOINT_URL=https://s3.us-west-004.backblazeb2.com
AWS_ACCESS_KEY_ID=your-b2-keyID
AWS_SECRET_ACCESS_KEY=your-b2-applicationKey
```

For Backblaze, create the bucket manually in the [Backblaze console](https://www.backblaze.com) first -- bucket creation via the S3-compatible API is not supported by B2. The endpoint URL region must match your bucket's region.

### Uploading image references

Image assets can be uploaded from their detail page with the **Upload Character Reference** control. Configure the defaults in `.env`:

```bash
S3_UPLOAD_BUCKET=your-character-reference-bucket
S3_UPLOAD_PUBLIC_URL=https://your-character-reference-bucket.s3.amazonaws.com
S3_UPLOAD_KEY_PREFIX=character-references
# S3_UPLOAD_ENDPOINT_URL=https://s3.us-west-004.backblazeb2.com
```

The UI can override the bucket and public URL for an individual upload. AWS credentials continue to come from the usual environment variables or mounted `~/.aws` credentials. The uploaded key is `<prefix>/<project>/<asset path>`.

Then init your project normally:
```bash
python dam_init.py my_project --provider backblaze
```

## Initializing a new project

Run `dam_init.py` once per project to set up the directory tree, git repo, DVC, and S3:

```bash
source .venv/bin/activate

# New project — creates everything from scratch
python dam_init.py <project_name>

# Existing project — wires up git, DVC, GitHub, and writes scripts non-destructively
python dam_init.py <project_name> --adopt

# Examples
python dam_init.py hokai_ep2
python dam_init.py hokai --adopt
python dam_init.py hokai_ep2 --projects-root /Volumes/CYBERMAN/Projects --bucket my-dam-bucket

# Initialize an existing project by absolute path
python dam_init.py /Volumes/CYBERMAN/Projects/hokai_ep2 --adopt
```

Use `--adopt` whenever the project directory already exists (e.g. you've been working in it before DAMnation was set up). It will leave existing files and any existing `.gitignore` untouched, add any missing asset subdirectories, and wire up git/DVC/GitHub from where things stand.

After init, two scripts are written to the project root:

| Script | Purpose |
|---|---|
| `dam_sync.sh` | Full workflow — `dvc add` new files, push to S3, git commit, index into DAMnation |
| `dam_post_add.sh` | Index only — use when you've already run `dvc add` and `git commit` manually |

Typical day-to-day workflow:

```bash
# From anywhere — always run from the damnation directory
cd /path/to/damnation

# Drop new assets into the project's assets/ subdirectory, then:
./dam_sync.sh hokai_ep2

# Or with a commit message:
./dam_sync.sh hokai_ep2 "Add sc01 hero shots"

# Or to sync just one subdirectory:
./dam_sync.sh hokai_ep2 "Add sc01 hero shots" generated_images

# Sync multiple projects with one shared commit message
./dam_sync.sh hokai_ep1 hokai_ep2 -m "Add reference assets"

# Sync only one subdirectory
./dam_sync.sh hokai_ep2 -s generated_images
```

**Tip:** Add a shell alias so you can run DAMnation scripts from anywhere without `cd`-ing first:

```bash
# Add to ~/.zshrc or ~/.bashrc
export DAMNATION_DIR=/path/to/damnation
alias dam='cd $DAMNATION_DIR && source .venv/bin/activate'
```

Then from any terminal:

```bash
dam && ./dam_sync.sh hokai_ep2
```

## Indexing assets

The indexer runs **on the host**, not inside the container. It reads your project files, generates thumbnails, and writes metadata into the shared database.

```bash
# Activate the host-side environment first
source .venv/bin/activate

# Index an asset directory within a project
python dam_index.py index <project_name> <asset_subdirectory>

# Examples
python dam_index.py index hokai_ep1 generated_images/
python dam_index.py index hokai_ep1 generated_video/sc01/
python dam_index.py index hokai_ep2 assets/
```

The `project_name` is matched against subdirectories under `PROJECTS_ROOT`. The `asset_subdirectory` is relative to `<project>/assets/`.

After indexing, the web UI reflects the new assets immediately — no container restart needed.
For non-MP4 video files, indexing also creates an H.264/AAC MP4 preview for browser playback.
These previews are stored beside the thumbnails in the shared thumbnail directory; re-index
existing videos to generate previews for assets indexed before preview support was enabled.

## DVC workflow

DVC commands also run **on the host** where your data lives:

```bash
# Track new files
dvc add assets/generated_images/

# Push to remote storage (S3)
dvc push

# Then index the new files
python dam_index.py index my_project generated_images/
```

## CLI tools (host-side)

All CLI tools are meant to be run on the host with the `.venv` activated.

```bash
# Search assets
python dam.py search <query> [project]
python dam.py search village hokai_ep1

# View thumbnail from last search result
python dam.py view <result_number>

# Download a file from last search result via DVC
python dam.py get <result_number>

# Direct download by project and path
python dam_get.py <project> <filepath>

# Mark a project as archived, retaining its database entries
python dam_index.py archive <project> <archive_source>
```

Asset detail pages include Git/DVC history when available. The DVC history panel provides a restore command; run it from the DAMnation directory on the host. Add `--copy` to keep the current file and restore the historical version as a dated copy:

```bash
./dam_restore.sh hokai_ep1 generated_images/scene.png <git_commit>
./dam_restore.sh hokai_ep1 generated_images/scene.png <git_commit> --copy
```

## Send to Final Cut Pro and Open in Native Applications

The web UI can send one asset from its detail page or multiple selected assets from
the index page to Final Cut Pro. Asset detail pages also provide native open
actions for GarageBand, Motion, and Photoshop. The browser opens a custom
`damnation://` URL; an optional native macOS URL handler then runs the host-side
exporter or application opener. These tools read the shared `assets.db` using
the host paths in `.env`, resolve files below `PROJECTS_ROOT`, and launch the
requested application. Flask does not try to launch a host application or infer
host paths from the Docker container.

### Install the macOS handler

Run this from the DAMnation checkout on the Mac that has the project files and
the host `.venv`:

```bash
tools/macos/install_fcp_handler.sh
```

The handler installs as `~/Applications/DAMnation Handler.app` and registers
the `damnation://` URL scheme. `./install.sh` also offers this installation
option on macOS; declining it does not affect the rest of DAMnation. To remove
the handler, run:

```bash
tools/macos/uninstall_fcp_handler.sh
```

### Usage

- Open an asset detail page and choose **Send to Final Cut Pro**, **Open in
  GarageBand**, **Open in Motion**, or **Open in Photoshop**, or select up to
  200 assets on the index page and choose the bulk Final Cut Pro action.
- Final Cut Pro opens an event named after each asset's project (or a name
  supplied with the exporter `--event` option).
- Asset tags are added as clip keywords. `favorite` and `rejected` review
  statuses become FCP ratings; other review statuses become `status:<name>`
  keywords.
- Run the exporter directly for scripting or diagnostics:

  ```bash
  source .venv/bin/activate
  python fcpxml_export.py --ids 12,15,40 --output /tmp/dam-assets.fcpxml
  python fcpxml_export.py --url 'damnation://send-to-fcp?ids=12,15,40' --open
  ```

### Limitations and troubleshooting

- This integration requires macOS and the optional handler. On other browsers,
  the Send to Final Cut Pro controls are hidden.
- The handler runs the Python environment and exporter from the checkout where
  it was installed. Reinstall it after moving the checkout or recreating `.venv`.
- Only locally available video, audio, and still-image files are exported.
  Motion/GarageBand bundles, unsupported file types, and missing files are
  reported and skipped. Assets present only in DVC/S3 must first be retrieved
  locally; the exporter does not download media from remote storage.
- Native open actions are available only for compatible local assets:
  `.band` bundles for GarageBand, `.motn` bundles for Motion, and `.psd` files
  for Photoshop. The application must be installed on the Mac.
- If the handler is not registered, rerun
  `tools/macos/install_fcp_handler.sh` and reload the page. If the app does not
  launch, confirm Final Cut Pro is installed and that macOS allows it to open
  FCPXML files. If `spctl --assess --type execute` reports that the helper has
  an invalid `Info.plist` or modified signature, rerun the installer; it
  re-signs the applet after configuring its URL scheme. Run the exporter
  directly to see detailed errors.
- Confirm `.env` points `DB_PATH` and `PROJECTS_ROOT` at the host database and
  project files; the Docker container's `/projects` path is not a valid host
  path for this operation.
- The handler runs with a minimal `PATH`, so the installer records where
  `ffprobe` lives. Install ffmpeg first (for example `brew install ffmpeg`) and
  rerun `tools/macos/install_fcp_handler.sh` if you install or move it later.
- If clicking **Send to Final Cut Pro** appears to do nothing, check
  `~/Library/Logs/DAMnation/handler.log`. The handler records each request, the
  exporter output, and any errors there, even when macOS suppresses
  notifications.

### Utilities

```bash
# Audit an FCP library for unused clips
python fcpxml_audit.py path/to/library.fcpxmld
python fcpxml_audit.py path/to/Info.fcpxml --unused-only --csv report.csv

# Mark clips used on a timeline in the DAM database
python fcpxml_audit.py /path/to/Info.fcpxml --mark-used-in-dam

# Restrict the update to one project, or preview the count without changing data
python fcpxml_audit.py /path/to/Info.fcpxml --mark-used-in-dam --dam-project hokai_ep1
python fcpxml_audit.py /path/to/Info.fcpxml --mark-used-in-dam --dry-run

# Clean up duplicate database entries
python cleanup_duplicates.py
python cleanup_duplicates.py --dry-run   # preview first
```

## Configuration reference

| Variable | Default | Description |
|---|---|---|
| `FLASK_ENV` | `production` | `development` enables debug mode and reloader |
| `DB_PATH` | `~/.dvc_dam/assets.db` | SQLite database path (host-side tools) |
| `THUMBNAIL_DIR` | next to DB | Thumbnail cache directory (host-side tools) |
| `PROJECTS_ROOT` | `/projects` | Root directory of your project repos |
| `GH_ORG` | `user` | GitHub org/username for DVC repo URLs |
| `DVC_REPO_URL_TEMPLATE` | `https://github.com/{org}/{project}.git` | URL template; `{org}` and `{project}` are substituted |
| `GIT_BRANCH` | `main` | Branch used for version restore |
| `GIT_SSH_COMMAND` | `ssh -o StrictHostKeyChecking=no` | SSH command for private repo access |
| `AWS_DEFAULT_REGION` | `us-east-1` | AWS region for DVC S3 remote |
| `WEB_PORT` | `5500` | Port the web UI listens on |
| `DB_DATA_PATH` | `./data` | Host path for database and thumbnails (Docker only) |
| `SSH_PATH` | `~/.ssh` | Host SSH directory mounted into container (Docker only) |
| `AWS_CREDENTIALS_PATH` | `~/.aws` | Host AWS credentials directory mounted into container (Docker only) |

### Path note: host tools vs container

The host-side tools (`dam_index.py`, `dam.py`, etc.) read `DB_PATH` and `PROJECTS_ROOT` from `.env` and use your actual host filesystem paths.

The container **overrides** `DB_PATH`, `THUMBNAIL_DIR`, and `PROJECTS_ROOT` with its internal mount paths (`/dam_data/...`, `/projects`) regardless of what `.env` says for those values. This is intentional — the container always uses consistent internal paths, and the volume mounts in `docker-compose.yml` connect them to wherever the data lives on your host.

You do not need to change `docker-compose.yml` unless you want to customize the mount structure. Setting `PROJECTS_ROOT` and `DB_DATA_PATH` in `.env` is enough.

## Docker notes

The container mounts:
- `DB_DATA_PATH` → `/dam_data` (read-write: database and thumbnails)
- `PROJECTS_ROOT` → `/projects` (read-only: your actual asset files)
- `SSH_PATH` → `/root/.ssh` (read-only: for private Git/DVC repos)
- `AWS_CREDENTIALS_PATH` → `/root/.aws` (read-only: for S3 access)

The container does **not** run the indexer or DVC. It only serves the web UI and reads the database produced by the host-side tools.

## Notes

- `.env` is gitignored. Never commit it.
- Use `python -m venv .venv` to isolate host-side dependencies.
- The database path used by host tools (`DB_PATH` in `.env`) must point to the same physical location as `DB_DATA_PATH` — they are two names for the same directory, one used by the host tools, one by Docker.
- If you use private repositories, provide SSH keys and AWS credentials via `SSH_PATH` and `AWS_CREDENTIALS_PATH`.
- S3 has no real directories. The per-project prefix (e.g. `s3://your-bucket/hokai_ep2/`) does not need to be created manually — it appears automatically on the first `dvc push`.
