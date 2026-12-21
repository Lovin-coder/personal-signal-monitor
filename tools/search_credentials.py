"""Current Windows user's search credentials, kept outside the project."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import win32crypt


ROOT = Path(os.environ['LOCALAPPDATA']) / 'CodexResearchMCP'
NAMES = {'baidu': 'baidu-search', 'tavily': 'tavily'}


def location(provider):
    return ROOT / (NAMES[provider] + '.dpapi')


def get(provider):
    path = location(provider)
    if not path.is_file():
        return ''
    return win32crypt.CryptUnprotectData(
        path.read_bytes(), NAMES[provider].encode(), None, None, 1
    )[1].decode('utf-8')


def save(provider, key):
    key = key.strip()
    if key.lower().startswith('bearer '):
        key = key[7:].strip()
    if not key or len(key) > 4096 or any(not 33 <= ord(c) <= 126 for c in key):
        raise ValueError('Invalid credential')
    name = NAMES[provider]
    raw = win32crypt.CryptProtectData(key.encode('utf-8'), name, name.encode(), None, None, 1)
    ROOT.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=ROOT, delete=False) as stream:
        stream.write(raw)
        temporary = Path(stream.name)
    try:
        os.replace(temporary, location(provider))
    finally:
        temporary.unlink(missing_ok=True)


def configured(provider):
    try:
        return bool(get(provider))
    except Exception:
        return False
