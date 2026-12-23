# DAMnation -- Self-hosted Digital Asset Management
# Copyright (C) 2026 Sean McGrath (github.com/sjmcgra)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# See LICENSE for the full license text, or visit:
# https://www.gnu.org/licenses/gpl-3.0.html
#
# Built with DAMnation -- powering Hokai (hokaiprime.com)

from flask import Flask, render_template, request, send_file, jsonify
import sqlite3
from pathlib import Path
import json
import hashlib
import shlex
import subprocess
import os
import git
import zipfile
import tempfile
import re
from datetime import datetime

from config import (
    DB_PATH, THUMBNAIL_DIR, PROJECTS_ROOT, get_repo_url, GIT_SSH_COMMAND,
    FLASK_ENV, GIT_BRANCH, S3_UPLOAD_BUCKET, S3_UPLOAD_PUBLIC_URL,
    S3_UPLOAD_ENDPOINT_URL, S3_UPLOAD_KEY_PREFIX, AWS_DEFAULT_REGION,
)
from dam_utils import resolve_asset_path as resolve_asset_path_from_root

app = Flask(__name__, template_folder='templates', static_folder='static')
app.config['ENV'] = FLASK_ENV
app.config['DEBUG'] = FLASK_ENV == 'development'

# Create directories if they don't exist
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
THUMBNAIL_DIR.mkdir(parents=True, exist_ok=True)

def get_db():
    """Get database connection"""
    try:
        conn = sqlite3.connect(str(DB_PATH))
        conn.row_factory = sqlite3.Row
        ensure_review_statuses_table(conn)
        ensure_review_status_column(conn)
        ensure_preview_path_column(conn)
        return conn
    except Exception as e:
        print(f"Database connection error: {e}")
        raise


BUILT_IN_REVIEW_STATUSES = ('approved', 'rejected', 'favorite')


def ensure_review_statuses_table(conn):
    """Ensure the review status definitions table exists and has built-ins."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS review_statuses (
            name TEXT PRIMARY KEY,
            is_builtin INTEGER NOT NULL DEFAULT 0
        )"""
    )
    conn.executemany(
        'INSERT OR IGNORE INTO review_statuses (name, is_builtin) VALUES (?, 1)',
        [(status,) for status in BUILT_IN_REVIEW_STATUSES],
    )
    conn.commit()


def get_review_statuses(conn):
    """Return configured review statuses in a stable display order."""
    return conn.execute(
        'SELECT name, is_builtin FROM review_statuses ORDER BY is_builtin DESC, name'
    ).fetchall()


def ensure_review_status_column(conn):
    """Ensure the review_status column exists in the assets table."""
    try:
        c = conn.cursor()
        c.execute("PRAGMA table_info(assets)")
        existing_columns = {row[1] for row in c.fetchall()}
        if 'review_status' not in existing_columns:
            c.execute("ALTER TABLE assets ADD COLUMN review_status TEXT")
            conn.commit()
            print("✓ Added review_status column to assets table")
    except sqlite3.OperationalError as e:
        # Table may not exist yet or DB may not be initialized by indexer.
        print(f"Database schema check skipped: {e}")
    except Exception as e:
        print(f"Error ensuring review_status column: {e}")


def ensure_preview_path_column(conn):
    """Ensure the preview_path column exists in the assets table."""
    try:
        c = conn.cursor()
        c.execute("PRAGMA table_info(assets)")
        existing_columns = {row[1] for row in c.fetchall()}
        if 'preview_path' not in existing_columns:
            c.execute("ALTER TABLE assets ADD COLUMN preview_path TEXT")
            conn.commit()
            print("✓ Added preview_path column to assets table")
    except sqlite3.OperationalError as e:
        print(f"Database schema check skipped: {e}")
    except Exception as e:
        print(f"Error ensuring preview_path column: {e}")


def initialize_database():
    """Create or migrate the shared database before serving requests."""
    from dam_index import DAMIndexer

    DAMIndexer(db_path=DB_PATH, projects_root=PROJECTS_ROOT)
    conn = get_db()
    conn.close()


def resolve_preview_path(project, filepath, preview_path=None):
    """Return only the deterministic preview associated with this asset."""
    if not project or not filepath:
        return None

    path_hash = hashlib.md5(str(filepath).encode()).hexdigest()[:8]
    expected_path = THUMBNAIL_DIR / project / 'previews' / f"{path_hash}_{Path(filepath).stem}.mp4"
    if preview_path:
        recorded_path = THUMBNAIL_DIR.parent / preview_path
        if recorded_path == expected_path and recorded_path.is_file() and recorded_path.stat().st_size > 0:
            return recorded_path

    if expected_path.is_file() and expected_path.stat().st_size > 0:
        return expected_path

    return None


def format_size(size_bytes):
    """Format bytes to human readable format"""
    if size_bytes is None:
        return "0 B"
    size_bytes = int(size_bytes)
    if size_bytes == 0:
        return "0 B"
    for unit in ['B', 'KB', 'MB', 'GB']:
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} TB"

def format_file_type(file_type):
    """Format file type for display"""
    if not file_type:
        return "Unknown"
    # Map specific types to user-friendly names
    type_map = {
        'application/x-motion': 'Motion',
        'application/x-garageband': 'GarageBand',
        'image/png': 'Image',
        'image/jpeg': 'Image',
        'image/webp': 'Image',
        'image/vnd.adobe.photoshop': 'Photoshop',
        'image/x-photoshop': 'Photoshop',
        'video/mp4': 'Video',
        'video/quicktime': 'Video',
        'video/x-msvideo': 'Video',
        'audio/wav': 'Audio',
        'audio/mpeg': 'Audio',
        'model/blender': '3D Model',
        'model/gltf-binary': '3D Model',
        'model/fbx': '3D Model',
        'model/obj': '3D Model',
    }
    # Check exact match first
    if file_type in type_map:
        return type_map[file_type]
    # Otherwise return first part (e.g., 'image' from 'image/jpeg')
    return file_type.split('/')[0].upper()


def asset_open_targets(asset):
    """Return compatible native application targets for an asset."""
    suffix = Path(asset.get('filepath') or '').suffix.lower()
    if asset.get('is_bundle') and suffix == '.band':
        return ['garageband']
    if asset.get('is_bundle') and suffix == '.motn':
        return ['motion']
    if suffix == '.psd':
        return ['photoshop']
    return []


def normalize_tags(tags):
    """Normalize tags into a comma-separated list string."""
    if tags is None:
        return ''

    tags_list = []
    if isinstance(tags, (list, tuple, set)):
        tags_list = list(tags)
    else:
        raw = str(tags).strip()
        if raw.startswith('[') and raw.endswith(']'):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    tags_list = parsed
                else:
                    tags_list = [raw]
            except Exception:
                tags_list = [t.strip() for t in raw.replace(';', ',').split(',') if t.strip()]
        else:
            tags_list = [t.strip() for t in raw.replace(';', ',').split(',') if t.strip()]

    normalized = []
    for tag in tags_list:
        if tag is None:
            continue
        tag = str(tag).strip()
        if not tag:
            continue
        tag = tag.lower()
        if tag not in normalized:
            normalized.append(tag)

    return ','.join(normalized)


def normalize_status(status):
    """Normalize review status values."""
    if status is None:
        return ''
    if isinstance(status, str):
        status_value = status.strip().lower()
    else:
        status_value = str(status).strip().lower()

    if not status_value or status_value == 'none':
        return ''
    if len(status_value) > 40 or not re.fullmatch(r'[a-z0-9][a-z0-9 _-]*', status_value):
        return ''
    return status_value


def file_type_filter(file_type, exclude=False):
    """Return SQL and parameters for a media-type filter."""
    if file_type == 'motion':
        sql = "file_type = ?"
        params = ['application/x-motion']
    elif file_type == 'garageband':
        sql = "file_type = ?"
        params = ['application/x-garageband']
    elif file_type == 'photoshop':
        sql = "file_type IN (?, ?, ?)"
        params = ['image/vnd.adobe.photoshop', 'image/x-photoshop', 'application/photoshop']
    else:
        sql = "file_type LIKE ?"
        params = [f"{file_type}%"]

    if exclude:
        sql = f"(file_type IS NULL OR NOT ({sql}))"

    return sql, params


def get_current_tags(conn):
    """Return all distinct normalized tags currently stored in the database."""
    rows = conn.execute(
        "SELECT tags FROM assets WHERE tags IS NOT NULL AND tags != ''"
    ).fetchall()
    tags = set()
    for row in rows:
        normalized = normalize_tags(row['tags'])
        if normalized:
            tags.update(normalized.split(','))
    return sorted(tags)


def resolve_asset_path(project, filepath):
    """Return the actual file path on disk and the relative path if the asset was moved."""
    return resolve_asset_path_from_root(project, filepath, PROJECTS_ROOT)


def is_asset_missing(project, filepath):
    """True when the file is absent and cannot be resolved to a moved copy."""
    _, resolved_path = resolve_asset_path(project, filepath)
    return resolved_path is None


@app.route('/')
def index():
    """Home page with search"""
    query = request.args.get('q', '')
    selected_projects = [
        project for project in request.args.getlist('project') if project
    ]
    file_type = request.args.get('type', '')
    exclude_type = request.args.get('exclude_type', '')
    selected_tags = normalize_tags(request.args.getlist('tag')).split(',')
    if selected_tags == ['']:
        selected_tags = []
    used_status = request.args.get('used', '')
    review_status = request.args.get('status', '')
    show_all = request.args.get('all', '').lower() == 'true'
    page = request.args.get('page', default=1, type=int)
    page = max(1, page)  # Ensure page is at least 1
    per_page = 20
    
    db = get_db()
    
    # Build base query
    sql = "SELECT * FROM assets WHERE 1=1"
    params = []
    
    if query:
        sql += " AND (tags LIKE ? OR filename LIKE ?)"
        params.extend([f"%{query}%", f"%{query}%"])
    
    if selected_projects:
        placeholders = ', '.join('?' for _ in selected_projects)
        sql += f" AND project IN ({placeholders})"
        params.extend(selected_projects)
    
    if file_type:
        type_sql, type_params = file_type_filter(file_type)
        sql += f" AND {type_sql}"
        params.extend(type_params)

    if exclude_type:
        type_sql, type_params = file_type_filter(exclude_type, exclude=True)
        sql += f" AND {type_sql}"
        params.extend(type_params)

    if selected_tags:
        tag_conditions = [
            "instr(',' || COALESCE(tags, '') || ',', ',' || ? || ',') > 0"
            for _ in selected_tags
        ]
        sql += f" AND ({' OR '.join(tag_conditions)})"
        params.extend(selected_tags)

    if used_status == 'used':
        sql += " AND used = 1"
    elif used_status == 'unused':
        sql += " AND (used = 0 OR used IS NULL)"

    if review_status and review_status != 'none':
        sql += " AND review_status = ?"
        params.append(review_status)
    elif review_status == 'none':
        sql += " AND (review_status IS NULL OR review_status = '')"
    
    sql += " ORDER BY indexed_date DESC"
    
    # Get total count for pagination (unique by filepath)
    count_sql = f"SELECT COUNT(DISTINCT filepath) as count FROM ({sql})"
    count_result = db.execute(count_sql, params).fetchone()
    total_count = count_result['count']
    
    # Remove duplicates by grouping - get latest entry for each filepath
    # Use a subquery to get the latest entry for each filepath
    group_sql = f"""
        SELECT DISTINCT 
            MIN(id) as id,
            project,
            filepath,
            filename,
            file_type,
            file_size,
            width,
            height,
            dvc_hash,
            thumbnail_path,
            preview_path,
            tags,
            review_status,
            created_date,
            indexed_date,
            git_commit,
            is_bundle,
            bundle_path,
            bundle_files,
            archived,
            archive_source,
            used
        FROM (
            {sql}
        )
        GROUP BY project, filepath
        ORDER BY indexed_date DESC
    """
    
    # Add pagination if not showing all
    if not show_all:
        offset = (page - 1) * per_page
        group_sql += f" LIMIT ? OFFSET ?"
        params.extend([per_page, offset])
    
    results = db.execute(group_sql, params).fetchall()
    
    # Fetch git version history for each result
    results_with_versions = []
    for asset in results:
        versions = []
        try:
            repo_path = PROJECTS_ROOT / asset['project']
            if repo_path.exists():
                repo = git.Repo(repo_path)
                # Git path needs to be relative to repo root (include 'assets/' prefix)
                git_filepath = f"assets/{asset['filepath']}"
                commits = list(repo.iter_commits(paths=git_filepath))
                
                # Only show commits for files with actual git history
                # (Skip DVC-tracked files which show up in assets.dvc commits instead)
                for commit in commits:
                    versions.append({
                        'hexsha': commit.hexsha[:8],
                        'author': commit.author.name,
                        'date': datetime.fromtimestamp(commit.committed_date).isoformat(),
                        'message': commit.message.strip()
                    })
        except Exception as e:
            print(f"Error getting versions for {asset['filepath']}: {e}")
        
        # Convert sqlite Row to dict and add versions
        asset_dict = dict(asset)
        asset_dict['versions'] = versions
        asset_dict['version_count'] = len(versions)

        asset_path, resolved_relative = resolve_asset_path(asset['project'], asset['filepath'])
        asset_dict['resolved_path'] = resolved_relative
        asset_dict['missing'] = not asset_path.exists()
        asset_dict['moved'] = bool(resolved_relative and resolved_relative != asset['filepath'])

        results_with_versions.append(asset_dict)
    
    # Calculate pagination info
    total_pages = (total_count + per_page - 1) // per_page if not show_all else 1
    has_next = page < total_pages if not show_all else False
    has_prev = page > 1
    
    # Get list of projects for filter
    projects = db.execute("SELECT DISTINCT project FROM assets ORDER BY project").fetchall()
    current_tags = get_current_tags(db)
    review_statuses = get_review_statuses(db)
    
    db.close()
    
    return render_template('index.html', 
                         results=results_with_versions, 
                         projects=projects,
                         query=query,
                         selected_projects=selected_projects,
                         selected_type=file_type,
                         selected_exclude_type=exclude_type,
                         selected_tags=selected_tags,
                         current_tags=current_tags,
                         selected_used=used_status,
                         selected_status=review_status,
                         format_file_type=format_file_type,
                         page=page,
                         total_pages=total_pages,
                         total_count=total_count,
                         has_next=has_next,
                         has_prev=has_prev,
                         show_all=show_all,
                         per_page=per_page,
                         review_statuses=review_statuses)

@app.route('/thumbnail/<path:thumb_path>')
def thumbnail(thumb_path):
    """Serve thumbnail image"""
    full_path = THUMBNAIL_DIR.parent / thumb_path
    if full_path.exists():
        return send_file(full_path, mimetype='image/jpeg')
    return "Thumbnail not found", 404

@app.route('/download/<project>/<path:filepath>')
def download(project, filepath):
    """Download file from local filesystem or S3 via DVC"""
    try:
        # Try local filesystem first (faster for production assets)
        file_path, resolved_relative = resolve_asset_path(project, filepath)
        if file_path.exists():
            filename = Path(resolved_relative or filepath).name
            return send_file(str(file_path), 
                           as_attachment=True, 
                           download_name=filename)
        
        # Fallback: retrieve from DVC/S3 for archived assets
        try:
            import tempfile
            import shutil
            
            # Create temporary file for DVC output
            with tempfile.NamedTemporaryFile(delete=False) as tmp:
                tmp_path = tmp.name
            
            # Use dvc get to retrieve from remote (S3)
            repo_url = get_repo_url(project)
            env = os.environ.copy()
            env["GIT_SSH_COMMAND"] = GIT_SSH_COMMAND
            result = subprocess.run([
                'dvc', 'get', '-o', tmp_path,
                repo_url,
                filepath
            ], capture_output=True, text=True, env=env)
            
            if result.returncode == 0 and Path(tmp_path).exists():
                filename = Path(filepath).name
                return send_file(tmp_path, 
                               as_attachment=True, 
                               download_name=filename)
            else:
                return f"File not found in S3: {result.stderr}", 404
                
        except Exception as dvc_err:
            return f"File not found locally or in S3: {str(dvc_err)}", 404
            
    except Exception as e:
        return f"Error: {str(e)}", 500

@app.route('/view/<project>/<path:filepath>')
def view_file(project, filepath):
    """View file in browser (stream for images, videos, audio)"""
    try:
        import mimetypes
        import tempfile

        db = get_db()
        try:
            asset = db.execute(
                "SELECT * FROM assets WHERE project = ? AND filepath = ? ORDER BY id DESC LIMIT 1",
                (project, filepath),
            ).fetchone()
        finally:
            db.close()

        preview_path = None
        if asset is not None:
            preview_path = asset['preview_path']

        resolved_preview = resolve_preview_path(project, filepath, preview_path)
        if resolved_preview:
            return send_file(str(resolved_preview), mimetype='video/mp4')

        # Try to get from local projects first
        file_path, resolved_relative = resolve_asset_path(project, filepath)
        
        if file_path.exists():
            mime_type, _ = mimetypes.guess_type(str(file_path))
            if mime_type is None:
                mime_type = 'application/octet-stream'

            viewable_types = ['image/', 'video/', 'audio/']
            is_viewable = any(mime_type.startswith(vt) for vt in viewable_types)

            if is_viewable:
                if mime_type.startswith('video/') and mime_type != 'video/mp4':
                    return send_file(str(file_path), mimetype='video/mp4')
                return send_file(str(file_path), mimetype=mime_type)
            return f"File type not viewable in browser: {mime_type}", 400
        
        # Fallback: retrieve from DVC/S3 for archived assets
        try:
            mime_type, _ = mimetypes.guess_type(filepath)
            if mime_type is None:
                mime_type = 'application/octet-stream'

            viewable_types = ['image/', 'video/', 'audio/']
            is_viewable = any(mime_type.startswith(vt) for vt in viewable_types)
            if not is_viewable:
                return f"File type not viewable in browser: {mime_type}", 400

            with tempfile.NamedTemporaryFile(delete=False) as tmp:
                tmp_path = tmp.name

            repo_url = get_repo_url(project)
            env = os.environ.copy()
            env["GIT_SSH_COMMAND"] = GIT_SSH_COMMAND
            result = subprocess.run([
                'dvc', 'get', '-o', tmp_path,
                repo_url,
                filepath
            ], capture_output=True, text=True, env=env)

            if result.returncode == 0 and Path(tmp_path).exists():
                if mime_type.startswith('video/') and mime_type != 'video/mp4':
                    return send_file(tmp_path, mimetype='video/mp4')
                return send_file(tmp_path, mimetype=mime_type)
            return f"File not found in S3: {result.stderr}", 404

        except Exception as dvc_err:
            return f"File not found locally or in S3: {str(dvc_err)}", 404

    except Exception as e:
        return f"Error: {str(e)}", 500

@app.route('/asset/<int:asset_id>')
def asset_detail(asset_id):
    """Show asset detail page with versions and download options"""
    # Capture the referring search URL so the back link returns to the right place
    return_to = request.args.get('return_to', '/')

    db = get_db()
    review_statuses = get_review_statuses(db)
    asset_row = db.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    
    if not asset_row:
        db.close()
        return "Asset not found", 404

    asset = dict(asset_row)
    asset['tags'] = normalize_tags(asset.get('tags'))
    asset['review_status'] = normalize_status(asset.get('review_status'))
    asset_path, _ = resolve_asset_path(asset['project'], asset['filepath'])
    asset['missing'] = not asset_path.exists()
    asset['open_targets'] = asset_open_targets(asset)
    
    # Get version history from git
    versions = []
    try:
        repo_path = PROJECTS_ROOT / asset['project']
        if repo_path.exists():
            repo = git.Repo(repo_path)
            # Get commits that modified this file (include assets/ prefix for git)
            git_filepath = f"assets/{asset['filepath']}"
            commits = list(repo.iter_commits(paths=git_filepath))
            # Only show if file has actual git history (not DVC-tracked)
            for commit in commits:
                versions.append({
                    'hexsha': commit.hexsha[:8],
                    'author': commit.author.name,
                    'date': datetime.fromtimestamp(commit.committed_date).isoformat(),
                    'message': commit.message.strip()
                })
    except Exception as e:
        print(f"Error getting versions: {e}")
    
    db.close()
    
    return render_template('asset_detail.html', 
                         asset=asset, 
                         versions=versions,
                         return_to=return_to,
                         review_statuses=review_statuses,
                         format_size=format_size,
                         format_file_type=format_file_type,
                         s3_upload_bucket=S3_UPLOAD_BUCKET,
                         s3_upload_public_url=S3_UPLOAD_PUBLIC_URL)


@app.route('/api/assets/<int:asset_id>/upload-s3', methods=['POST'])
def upload_asset_to_s3(asset_id):
    """Upload a local image asset to an S3-compatible bucket."""
    import mimetypes

    db = get_db()
    try:
        asset_row = db.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    finally:
        db.close()

    if not asset_row:
        return jsonify({'success': False, 'error': 'Asset not found'}), 404
    asset = dict(asset_row)
    if not (asset.get('file_type') or '').startswith('image/'):
        return jsonify({'success': False, 'error': 'Only image assets can be uploaded'}), 400

    file_path, resolved_relative = resolve_asset_path(asset['project'], asset['filepath'])
    if not file_path.is_file():
        return jsonify({'success': False, 'error': 'Asset is not available on the local filesystem'}), 400

    payload = request.get_json(silent=True) or request.form
    bucket = (payload.get('bucket') or S3_UPLOAD_BUCKET).strip()
    public_url = (payload.get('public_url') or S3_UPLOAD_PUBLIC_URL).strip().rstrip('/')
    if not bucket:
        return jsonify({'success': False, 'error': 'Configure an S3 bucket name'}), 400

    safe_prefix = S3_UPLOAD_KEY_PREFIX.strip('/')
    relative_key = Path(resolved_relative or asset['filepath']).as_posix().lstrip('/')
    object_key = '/'.join(part for part in (safe_prefix, asset['project'], relative_key) if part)
    content_type = asset.get('file_type') or mimetypes.guess_type(str(file_path))[0] or 'application/octet-stream'

    try:
        import boto3

        client = boto3.client(
            's3',
            region_name=AWS_DEFAULT_REGION,
            endpoint_url=S3_UPLOAD_ENDPOINT_URL or None,
        )
        client.upload_file(
            str(file_path),
            bucket,
            object_key,
            ExtraArgs={'ContentType': content_type},
        )
    except Exception as error:
        return jsonify({'success': False, 'error': f'S3 upload failed: {error}'}), 502

    if public_url:
        object_url = f'{public_url}/{object_key}'
    elif S3_UPLOAD_ENDPOINT_URL:
        object_url = f'{S3_UPLOAD_ENDPOINT_URL.rstrip("/")}/{bucket}/{object_key}'
    else:
        object_url = f'https://{bucket}.s3.{AWS_DEFAULT_REGION}.amazonaws.com/{object_key}'

    return jsonify({
        'success': True,
        'bucket': bucket,
        'key': object_key,
        'url': object_url,
    })


@app.route('/api/assets/<int:asset_id>/tags', methods=['POST'])
def update_asset_tags(asset_id):
    """Update tags for an asset and preserve them across index updates."""
    try:
        tags_value = ''
        if request.is_json:
            tags_value = request.json.get('tags', '')
        else:
            tags_value = request.form.get('tags', '')

        normalized_tags = normalize_tags(tags_value)
        db = get_db()
        db.execute('UPDATE assets SET tags = ? WHERE id = ?', (normalized_tags, asset_id))
        db.commit()
        db.close()

        return jsonify({'success': True, 'tags': normalized_tags})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/assets/<int:asset_id>/status', methods=['POST'])
def update_asset_status(asset_id):
    """Update the review status for an asset."""
    try:
        status_value = ''
        if request.is_json:
            status_value = request.json.get('status', '')
        else:
            status_value = request.form.get('status', '')

        db = get_db()
        normalized = normalize_status(status_value)
        if normalized:
            known_status = db.execute(
                'SELECT 1 FROM review_statuses WHERE name = ?', (normalized,)
            ).fetchone()
            if not known_status:
                db.close()
                return jsonify({'success': False, 'error': 'Unknown review status'}), 400
        db.execute('UPDATE assets SET review_status = ? WHERE id = ?', (normalized, asset_id))
        db.commit()
        db.close()

        return jsonify({'success': True, 'review_status': normalized})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/review-statuses', methods=['POST'])
def create_review_status():
    """Create a custom review status."""
    data = request.get_json(silent=True) or {}
    status = normalize_status(data.get('name', ''))
    if not status:
        return jsonify({'success': False, 'error': 'Use 1-40 letters, numbers, spaces, hyphens, or underscores'}), 400

    try:
        db = get_db()
        db.execute('INSERT INTO review_statuses (name, is_builtin) VALUES (?, 0)', (status,))
        db.commit()
        db.close()
        return jsonify({'success': True, 'name': status})
    except sqlite3.IntegrityError:
        return jsonify({'success': False, 'error': 'That review status already exists'}), 409
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/review-statuses/<path:status>', methods=['DELETE'])
def delete_review_status(status):
    """Delete a custom review status and clear it from assigned assets."""
    normalized = normalize_status(status)
    if not normalized:
        return jsonify({'success': False, 'error': 'Invalid review status'}), 400

    try:
        db = get_db()
        row = db.execute(
            'SELECT is_builtin FROM review_statuses WHERE name = ?', (normalized,)
        ).fetchone()
        if not row:
            db.close()
            return jsonify({'success': False, 'error': 'Review status not found'}), 404
        if row['is_builtin']:
            db.close()
            return jsonify({'success': False, 'error': 'Built-in review statuses cannot be deleted'}), 400
        db.execute('UPDATE assets SET review_status = NULL WHERE review_status = ?', (normalized,))
        db.execute('DELETE FROM review_statuses WHERE name = ?', (normalized,))
        db.commit()
        db.close()
        return jsonify({'success': True, 'name': normalized})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/assets/bulk-edit', methods=['POST'])
def bulk_edit_assets():
    """Update tags and/or review status for several assets at once."""
    data = request.get_json(silent=True) or {}
    asset_ids = data.get('asset_ids', [])
    if not isinstance(asset_ids, list) or not asset_ids:
        return jsonify({'success': False, 'error': 'asset_ids must be a non-empty list'}), 400

    updates = []
    if 'tags' in data:
        tags_value = normalize_tags(data['tags'])
        if data.get('append_tags', True):
            db = get_db()
            placeholders = ','.join('?' for _ in asset_ids)
            existing_tags = db.execute(
                f'SELECT id, tags FROM assets WHERE id IN ({placeholders})', asset_ids
            ).fetchall()
            db.close()
            existing_by_id = {row['id']: row['tags'] for row in existing_tags}
            updates.append(('tags_by_id', (tags_value, existing_by_id)))
        else:
            updates.append(('tags', tags_value))
    if 'status' in data:
        status = normalize_status(data['status'])
        if status and status not in BUILT_IN_REVIEW_STATUSES:
            db = get_db()
            known_status = db.execute(
                'SELECT 1 FROM review_statuses WHERE name = ?', (status,)
            ).fetchone()
            db.close()
            if not known_status:
                return jsonify({'success': False, 'error': 'Unknown review status'}), 400
        updates.append(('review_status', status))
    if not updates:
        return jsonify({'success': False, 'error': 'Provide tags or status'}), 400

    try:
        normalized_ids = [int(asset_id) for asset_id in asset_ids]
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'asset_ids must contain integers'}), 400

    try:
        db = get_db()
        placeholders = ','.join('?' for _ in normalized_ids)
        existing = db.execute(
            f'SELECT id FROM assets WHERE id IN ({placeholders})', normalized_ids
        ).fetchall()
        existing_ids = {row['id'] for row in existing}
        if existing_ids != set(normalized_ids):
            db.close()
            return jsonify({'success': False, 'error': 'One or more assets were not found'}), 404

        for column, value in updates:
            if column == 'tags_by_id':
                incoming_tags, existing_by_id = value
                for asset_id in normalized_ids:
                    combined_tags = normalize_tags(
                        [existing_by_id.get(asset_id, ''), incoming_tags]
                    )
                    db.execute('UPDATE assets SET tags = ? WHERE id = ?', (combined_tags, asset_id))
            else:
                db.execute(
                    f'UPDATE assets SET {column} = ? WHERE id IN ({placeholders})',
                    [value, *normalized_ids]
                )
        db.commit()
        db.close()
        return jsonify({'success': True, 'updated': len(normalized_ids)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/assets/bulk-download', methods=['POST'])
def bulk_download_assets():
    """Download several locally available assets as a ZIP archive."""
    data = request.get_json(silent=True) or {}
    asset_ids = data.get('asset_ids', [])
    if not isinstance(asset_ids, list) or not asset_ids:
        return jsonify({'success': False, 'error': 'asset_ids must be a non-empty list'}), 400

    try:
        normalized_ids = [int(asset_id) for asset_id in asset_ids]
        db = get_db()
        placeholders = ','.join('?' for _ in normalized_ids)
        assets = db.execute(
            f'SELECT id, project, filepath FROM assets WHERE id IN ({placeholders})', normalized_ids
        ).fetchall()
        db.close()
        if len(assets) != len(set(normalized_ids)):
            return jsonify({'success': False, 'error': 'One or more assets were not found'}), 404

        temp_zip = tempfile.NamedTemporaryFile(delete=False, suffix='.zip')
        missing = []
        used_names = set()
        with zipfile.ZipFile(temp_zip.name, 'w', zipfile.ZIP_DEFLATED) as archive:
            for asset in assets:
                file_path, resolved_relative = resolve_asset_path(asset['project'], asset['filepath'])
                if not file_path.is_file():
                    missing.append(asset['filepath'])
                    continue
                archive_name = f"{asset['project']}/{resolved_relative or asset['filepath']}"
                if archive_name in used_names:
                    continue
                used_names.add(archive_name)
                archive.write(file_path, archive_name)

        if not used_names:
            os.unlink(temp_zip.name)
            return jsonify({'success': False, 'error': 'None of the selected assets are available locally', 'missing': missing}), 404

        response = send_file(temp_zip.name, as_attachment=True, download_name='dam-assets.zip')
        response.headers['X-DAM-Missing-Assets'] = str(len(missing))
        return response
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'asset_ids must contain integers'}), 400
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/assets/<int:asset_id>/dvc-history')
def api_asset_dvc_history(asset_id):
    """Get DVC version history for a specific asset file.

    Walks git commits on the subdir's .dvc pointer file and extracts
    per-file hash and size from each version's directory manifest.
    Works for any file in any DVC-tracked subdirectory.
    """
    db = get_db()
    asset = db.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    db.close()

    if not asset:
        return jsonify({'error': 'Asset not found'}), 404

    filepath   = asset['filepath']                        # e.g. motion/return to hokai prime 360-4/file.motn
    project    = asset['project']                         # e.g. hokai
    filename   = Path(filepath).name                      # e.g. file.motn
    # DVC tracks at the TOP-LEVEL asset subdir only (e.g. assets/motion.dvc)
    # so we need just the first path component, not the full parent path.
    top_subdir = Path(filepath).parts[0]                  # e.g. motion
    rel_path   = str(Path(*Path(filepath).parts[1:]))     # e.g. return to hokai prime 360-4/file.motn
    dvc_ref    = f"assets/{top_subdir}.dvc"               # git path to the .dvc pointer file

    try:
        repo_path = PROJECTS_ROOT / project
        if not repo_path.exists():
            return jsonify({'error': f'Project not found: {project}'}), 404

        repo      = git.Repo(repo_path)
        cache_dir = repo_path / '.dvc' / 'cache' / 'files' / 'md5'

        history = []

        for commit in repo.iter_commits(paths=dvc_ref):
            try:
                # Read the .dvc file content at this commit
                dvc_content = (commit.tree / 'assets' / f'{top_subdir}.dvc').data_stream.read()
                import yaml
                dvc_data    = yaml.safe_load(dvc_content)
                dir_md5     = dvc_data['outs'][0]['md5']  # e.g. abc123.dir

                # The directory manifest is cached at .dvc/cache/files/md5/ab/c123.dir
                manifest_path = cache_dir / dir_md5[:2] / dir_md5[2:]
                file_size     = None
                file_md5      = None

                if manifest_path.exists():
                    manifest = json.loads(manifest_path.read_text())
                    for entry in manifest:
                        # relpath in the manifest is relative to the tracked subdir
                        # e.g. "return to hokai prime 360-4/file.motn"
                        if entry.get('relpath') == rel_path or entry.get('relpath') == filename:
                            file_md5  = entry['md5']
                            file_cache = cache_dir / file_md5[:2] / file_md5[2:]
                            if file_cache.exists():
                                file_size = file_cache.stat().st_size
                            break

                # Only include versions where this specific file existed
                if file_md5 is not None:
                    history.append({
                        'commit':       commit.hexsha,
                        'short_commit': commit.hexsha[:8],
                        'date':         datetime.fromtimestamp(commit.committed_date).strftime('%Y-%m-%d %H:%M'),
                        'message':      commit.message.strip(),
                        'author':       commit.author.name,
                        'file_md5':     file_md5,
                        'file_size':    file_size,
                        'dir_md5':      dir_md5,
                        'subdir':       top_subdir,
                        'filename':     filename,
                        'project':      project,
                    })
            except Exception as e:
                # Log the error so we can see what's failing
                print(f"DVC history error at commit {commit.hexsha[:8]}: {type(e).__name__}: {e}")
                continue

        return jsonify({
            'filepath': filepath,
            'project':  project,
            'subdir':   top_subdir,
            'filename': filename,
            'history':  history,
        })

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/assets/<int:asset_id>/restore-command')
def api_restore_command(asset_id):
    """Generate the dam_restore.sh command for a specific version."""
    commit = request.args.get('commit', '')
    mode   = request.args.get('mode', 'inplace')  # inplace or copy

    db   = get_db()
    asset = db.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    db.close()

    if not asset:
        return jsonify({'error': 'Asset not found'}), 404
    if not commit:
        return jsonify({'error': 'commit parameter required'}), 400

    project  = asset['project']
    filepath = asset['filepath']

    command_parts = ['./dam_restore.sh', project, filepath, commit]
    if mode == 'copy':
        command_parts.append('--copy')

    command = ' '.join(shlex.quote(part) for part in command_parts)

    return jsonify({
        'command':  command,
        'project':  project,
        'filepath': filepath,
        'commit':   commit,
        'mode':     mode,
    })


@app.route('/api/assets/<int:asset_id>/versions')
def api_asset_versions(asset_id):
    """API endpoint to get asset version history (git commits, not DVC).
    For DVC version history use /api/assets/<id>/dvc-history instead."""
    db = get_db()
    asset = db.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    
    if not asset:
        db.close()
        return jsonify({'error': 'Asset not found'}), 404
    
    versions = []
    try:
        repo_path = PROJECTS_ROOT / asset['project']
        if repo_path.exists():
            repo = git.Repo(repo_path)
            # Git path needs to be relative to repo root (include 'assets/' prefix)
            git_filepath = f"assets/{asset['filepath']}"
            commits = list(repo.iter_commits(paths=git_filepath))
            # Only show if file has actual git history (not DVC-tracked)
            for commit in commits:
                versions.append({
                    'hexsha': commit.hexsha,
                    'short_sha': commit.hexsha[:8],
                    'author': commit.author.name,
                    'date': datetime.fromtimestamp(commit.committed_date).isoformat(),
                    'message': commit.message.strip()
                })
    except Exception as e:
        print(f"Error getting versions: {e}")

    
    db.close()
    return jsonify(versions)

@app.route('/download/<project>/version/<version>/<path:filepath>')
def download_version(project, version, filepath):
    """Download specific version of file from DVC"""
    try:
        repo_path = PROJECTS_ROOT / project
        
        # Checkout specific version
        result = subprocess.run([
            'git', 'checkout', version, '--', filepath
        ], cwd=repo_path, capture_output=True, text=True)
        
        if result.returncode != 0:
            return f"Git checkout failed: {result.stderr}", 500
        
        # Pull from DVC for that version
        result = subprocess.run([
            'dvc', 'checkout', filepath
        ], cwd=repo_path, capture_output=True, text=True)
        
        if result.returncode != 0:
            return f"DVC checkout failed: {result.stderr}", 500
        
        # Copy to temp location
        file_path = repo_path / filepath
        temp_path = Path(f'/tmp/download_{version[:8]}')
        
        import shutil
        shutil.copy(file_path, temp_path)
        
        # Return to configured branch
        subprocess.run(['git', 'checkout', GIT_BRANCH], cwd=repo_path)
        subprocess.run(['dvc', 'checkout'], cwd=repo_path)
        
        filename = Path(filepath).name
        return send_file(str(temp_path), 
                       as_attachment=True, 
                       download_name=f"{Path(filepath).stem}_v{version[:8]}{Path(filepath).suffix}")
            
    except Exception as e:
        return f"Error: {str(e)}", 500

@app.route('/api/archive/<int:asset_id>', methods=['POST'])
def archive_asset(asset_id):
    """Mark an asset as archived and optionally set archive source"""
    try:
        archive_source = request.json.get('archive_source', '') if request.is_json else ''
        
        db = get_db()
        db.execute('UPDATE assets SET archived=1, archive_source=? WHERE id=?', 
                   (archive_source, asset_id))
        db.commit()
        db.close()
        
        return jsonify({'success': True, 'message': f'Asset {asset_id} marked as archived'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/unarchive/<int:asset_id>', methods=['POST'])
def unarchive_asset(asset_id):
    """Mark an asset as active again"""
    try:
        db = get_db()
        db.execute('UPDATE assets SET archived=0, archive_source=NULL WHERE id=?', 
                   (asset_id,))
        db.commit()
        db.close()
        
        return jsonify({'success': True, 'message': f'Asset {asset_id} marked as active'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/stats')
def stats():
    """Show statistics"""
    db = get_db()
    
    stats_data = {
        'total_assets': db.execute("SELECT COUNT(*) as count FROM assets").fetchone()['count'],
        'by_project': [],
        'by_type': [],
        'total_size': db.execute("SELECT SUM(file_size) as size FROM assets").fetchone()['size'] or 0
    }
    
    # Convert dicts to lists for template
    projects = db.execute("SELECT project, COUNT(*) as count FROM assets GROUP BY project ORDER BY count DESC").fetchall()
    types = db.execute("SELECT file_type, COUNT(*) as count FROM assets GROUP BY file_type ORDER BY count DESC").fetchall()
    
    stats_data['by_project'] = [{'name': p['project'], 'count': p['count']} for p in projects]
    stats_data['by_type'] = [{'name': format_file_type(t['file_type']), 'count': t['count']} for t in types]
    
    db.close()
    
    return render_template('stats.html', 
                         stats=stats_data, 
                         format_size=format_size,
                         format_file_type=format_file_type,
                         now=datetime.now().strftime('%Y-%m-%d %H:%M:%S'))

@app.route('/download-bundle/<project>/<path:bundle_path>')
def download_bundle(project, bundle_path):
    """Download entire Motion project bundle as zip"""
    import zipfile
    import tempfile
    
    try:
        # Full path to the bundle directory
        full_bundle_path = PROJECTS_ROOT / project / "assets" / bundle_path
        
        if not full_bundle_path.exists():
            return f"Bundle not found: {bundle_path}", 404
        
        # Create temporary zip file
        temp_zip = tempfile.NamedTemporaryFile(delete=False, suffix='.zip')
        
        with zipfile.ZipFile(temp_zip.name, 'w', zipfile.ZIP_DEFLATED) as zipf:
            # Add all files in the bundle directory
            for file_path in full_bundle_path.rglob('*'):
                if file_path.is_file():
                    arcname = file_path.relative_to(full_bundle_path.parent)
                    zipf.write(file_path, arcname)
        
        bundle_name = Path(bundle_path).name
        return send_file(temp_zip.name,
                        as_attachment=True,
                        download_name=f"{bundle_name}.zip")
        
    except Exception as e:
        return f"Error: {str(e)}", 500

# Error handlers
@app.errorhandler(404)
def not_found(error):
    """Handle 404 errors"""
    return render_template('404.html'), 404

@app.errorhandler(500)
def internal_error(error):
    """Handle 500 errors"""
    return render_template('500.html'), 500

if __name__ == '__main__':
    initialize_database()
    app.run(host='0.0.0.0', port=5500, debug=True)