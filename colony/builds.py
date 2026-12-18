"""One small static app from a tested tree. Only the named files go into the private copy."""
from functools import lru_cache
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

from . import board, lead, tailscale

TYPES = {'.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript',
         '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp',
         '.gif': 'image/gif', '.svg': 'image/svg+xml'}
LIMIT = 8 * 1024 * 1024
NAME = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*')
REF = re.compile(r'build:([0-9a-f]{64})')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def path(key):
    if not re.fullmatch('[0-9a-f]{64}', key):
        raise ValueError('Invalid build ID.')
    return board.home() / 'review-builds' / (key + '.zip')


def freeze(root, directory, files, commit):
    group = lead.info(root)
    source = lead.source_of(group)
    if not re.fullmatch(r'[0-9a-f]{7,64}', commit):
        raise ValueError('Give the tested Git revision with --commit.')
    revision = lead.git(source, 'rev-parse', '--verify', commit + '^{commit}')
    if directory != '.' and not NAME.fullmatch(directory):
        raise ValueError('Give a project-relative static app directory.')
    if 'index.html' not in files or len(files) > 128 or len(set(files)) != len(files):
        raise ValueError('Name index.html and each asset once with --include (up to 128 files).')
    if any(not NAME.fullmatch(n) or len(n) > 240 or Path(n).suffix not in TYPES for n in files):
        raise ValueError('Use simple relative filenames for HTML, CSS, JavaScript and images.')
    # Read blobs, never follow a link, copy a working tree or include unlisted siblings.
    names = {str(Path(directory) / name): name for name in files}
    rows = lead.git(source, 'ls-tree', '-rz', '-l', revision, '--', *names).rstrip('\0')
    blobs = {}
    for row in rows.split('\0') if rows else []:
        meta, filename = row.split('\t', 1)
        mode, kind, oid, size = meta.split()
        if filename in names and mode in ('100644', '100755') and kind == 'blob':
            blobs[names[filename]] = (oid, int(size))
    if set(blobs) != set(files) or sum(size for _, size in blobs.values()) > LIMIT:
        raise ValueError('Include only regular files in that commit, up to 8 MiB in total.')
    data, hashes = io.BytesIO(), {}
    with zipfile.ZipFile(data, 'w') as archive:
        for name, (oid, size) in sorted(blobs.items()):
            result = subprocess.run(['git', '-C', str(source), 'cat-file', 'blob', oid], capture_output=True)
            if result.returncode or len(result.stdout) != size:
                raise ValueError('Could not read the tested files.')
            hashes[name] = digest(result.stdout)
            archive.writestr(zipfile.ZipInfo(name), result.stdout)
        archive.comment = json.dumps(dict(project=group['id'], commit=revision, files=hashes)).encode()
    key = digest(data.getvalue())
    target = path(key)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        temp.write(data.getvalue())
    os.replace(temp.name, target)
    return 'build:' + key


@lru_cache(maxsize=8)
def _checked(file, key, stamp):
    # The board checks review status frequently. Recheck on replacement or change.
    data = file.read_bytes()
    if digest(data) != key:
        return None
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return json.loads(archive.comment)


def manifest(key):
    try:
        file = path(key)
        st = file.stat()
        return _checked(file, key, (st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size))
    except (ValueError, OSError, zipfile.BadZipFile):
        return None


def href(ref):
    return '/builds/' + REF.fullmatch(ref)[1] + '/'


def frame(base, project, revision):
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{board.e(project)} · Build {revision[:9]}</title>
<style>
:root{{color-scheme:light dark}}body{{margin:0;height:100vh;height:100dvh;display:flex;flex-direction:column;
font:600 14px system-ui}}header{{display:flex;align-items:center;gap:10px;padding:0 14px;min-height:48px;
border-bottom:1px solid #8795af55}}strong{{white-space:nowrap;text-overflow:ellipsis;overflow:hidden}}
span{{margin-left:auto;color:light-dark(#1853b3,#98c6ff);white-space:nowrap}}
code{{user-select:all;font-size:13px}}iframe{{border:0;flex:1;width:100%;min-height:0}}
</style><header><strong>{board.e(project)}</strong><span>Review build</span>
<code title="{revision}">{revision[:9]}</code></header>
<iframe title="Review build" sandbox="allow-scripts" src="{base}index.html"></iframe></html>""".encode()


def serve(handler, url, projects):
    if not tailscale.own_device(handler.client_address[0]):
        return handler._send(403, b'Private build. Open on this machine or through Tailscale.')
    match = re.fullmatch(r'/builds/([0-9a-f]{64})/(?:files/(.+))?', url)
    if not match:
        return handler._send(404, b'No such build.')
    key, name = match.groups()
    base = f'/builds/{key}/files/'
    try:
        data = path(key).read_bytes()
        if digest(data) != key:
            raise ValueError
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            meta = json.loads(archive.comment)
            root = next((p for p in projects if (lead.read_group(p) or {}).get('id', lead.identity(p))
                         == meta['project']), None)
            if root is None or not re.fullmatch('[0-9a-f]{40,64}', meta['commit']):
                raise ValueError
            host = handler.headers.get('Host', '')
            if not re.fullmatch(r'[a-zA-Z0-9.\[\]:-]+', host):
                raise ValueError
            assets = host + base
            policy = "default-src 'none'; base-uri 'none'; form-action 'none'; "
            if not name:
                body = frame(base, board.name_of(root), meta['commit'])
                mime = TYPES['.html']
                policy += f"frame-ancestors 'none'; style-src 'unsafe-inline'; frame-src {assets}"
            else:
                mime = TYPES[Path(name).suffix]
                body = archive.read(name)
                if digest(body) != meta['files'][name]:
                    raise ValueError
                policy += (f"sandbox allow-scripts; frame-ancestors 'self'; script-src {assets} 'unsafe-inline'; "
                           f"style-src {assets} 'unsafe-inline'; img-src {assets} data:")
    except (ValueError, OSError, KeyError, zipfile.BadZipFile):
        return handler._send(404, b'This review build is missing or has changed. Ask the project to restore it.')
    handler.send_response(200)
    handler.send_header('Content-Type', mime)
    handler.send_header('Content-Security-Policy', policy)
    handler.send_header('X-Content-Type-Options', 'nosniff')
    handler.send_header('Referrer-Policy', 'no-referrer')
    handler.send_header('Cache-Control', 'private, no-store')
    handler.send_header('Content-Length', str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)
