"""Package: run `wam package-inline .`, then apply this app's runtime specifics (port, pinned base image, private data
dir) and compress the inline payload. Run from the repo root:  python3 tools/package.py   (verify: --check)"""
import base64
import json
import re
import subprocess
import sys
import zlib
from pathlib import Path

root = Path(__file__).resolve().parent.parent
APP = 'news'
PORT = '8846'
PAT = re.compile(r"json\.loads\(base64\.b64decode\('([A-Za-z0-9+/=]+)'\)\)")
ZPAT = re.compile(r"json\.loads\(zlib\.decompress\(base64\.b64decode\('([A-Za-z0-9+/=]+)'\)\)\)")

if '--check' in sys.argv:
    import yaml
    compose = yaml.safe_load((root / 'runtipi/docker-compose.yml').read_text())
    command = compose['services'][APP]['command'][-1]
    m = ZPAT.search(command)
    assert m, 'compressed inline payload missing'
    files = json.loads(zlib.decompress(base64.b64decode(m.group(1))))
    for name, text in files.items():
        assert (root / name).read_text() == text, f'stale packaged source: {name}'
    assert 'app/server.py' in files and 'web/app.js' in files
    compile(command, '<inline>', 'exec')
    print(f'PASS: {len(files)} embedded runtime files match source; argument {len(command.encode())} bytes')
    raise SystemExit(0)

subprocess.run(['wam', 'package-inline', str(root)], check=True, stdout=subprocess.DEVNULL)
p = root / 'runtipi' / 'docker-compose.yml'
t = p.read_text()
m = PAT.search(t)
if m:  # older wam: plain base64 payload, compressed here
    files = json.loads(base64.b64decode(m.group(1)))
    blob = base64.b64encode(zlib.compress(json.dumps(files).encode(), 9)).decode()
    t = t[:m.start()] + f"json.loads(zlib.decompress(base64.b64decode('{blob}')))" + t[m.end():]
    t = t.replace('import base64,json,pathlib,runpy', 'import base64,json,pathlib,runpy,zlib', 1)
else:  # current wam compresses the payload itself
    m = ZPAT.search(t)
    if not m:
        raise SystemExit('package template changed: inline payload not found')
    blob = m.group(1)
    files = json.loads(zlib.decompress(base64.b64decode(blob)))
swaps = [
    ('    image: python:3.12-alpine\n',
     '    image: python:3.12-alpine@sha256:1b668429b3511ab407d8e00648891631b0b1a4d7e15e3ca70f38ab5b91ad4ab4\n    pids_limit: 64\n'),
    ("      PORT: '8799'\n", f"      PORT: '{PORT}'\n      BIND: 0.0.0.0\n      PYTHONDONTWRITEBYTECODE: '1'\n"),
    ('      DATA_DIR: /data\n', '      DATA_DIR: /data/private\n'),
]
for old, new in swaps:
    if t.count(old) != 1:
        raise SystemExit(f'package template changed; expected one {old.strip()!r}, found {t.count(old)}')
    t = t.replace(old, new)
t = t.replace('internal_port: 8799', f'internal_port: {PORT}')
assert '/data/private' in t and '@sha256:' in t and '8799' not in t.replace(blob, ''), 'port/data swaps incomplete'
p.write_text(t)
print('packaged', p.relative_to(root), f'({len(files)} files, {len(blob)} b64 bytes)')
