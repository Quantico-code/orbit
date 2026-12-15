"""Encrypted secrets. Values never leave this module through list APIs."""
import json
import os
import re
import time
import uuid
from functools import lru_cache
from cryptography.fernet import Fernet
from fastapi import APIRouter, HTTPException
from . import config, db

router = APIRouter(prefix='/api/secrets')
KEY_RE = re.compile(r'^[A-Z][A-Z0-9_]{1,63}$')
_KNOWN = set()


@lru_cache(maxsize=8)
def _cipher(root):
    root.mkdir(parents=True, exist_ok=True)
    path = root / 'secret.key'
    if path.exists():
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return Fernet(path.read_bytes())
    key = Fernet.generate_key()
    if not os.getenv('ORBIT_HOME') and not os.getenv('ORBIT_NO_KEYRING'):
        try:
            import keyring
            saved = keyring.get_password('Orbit', 'secret-key')
            if saved:
                return Fernet(saved.encode())
            keyring.set_password('Orbit', 'secret-key', key.decode())
            return Fernet(key)
        except Exception:
            pass
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(key)
    return Fernet(key)


def _root():
    from pathlib import Path
    return Path(config.ROOT)


def encrypt_text(text):
    return _cipher(_root()).encrypt(str(text).encode()).decode()


def decrypt_text(token):
    return _cipher(_root()).decrypt(token.encode() if isinstance(token, str) else token).decode()


def validate_key(key):
    key = str(key or '').strip().upper()
    if not KEY_RE.fullmatch(key):
        raise ValueError('Use 2–64 letters, digits or underscores. Start with a letter.')
    return key


def matches(scope, machine):
    if not isinstance(scope, dict):
        return False
    if scope.get('all') is True:
        return True
    ids = scope.get('machine_ids') or []
    groups = scope.get('groups') or []
    return machine.get('id') in ids or (machine.get('grp') is not None and machine.get('grp') in groups)


def scope_json(scope):
    if isinstance(scope, dict) and len(scope) == 1:
        if scope.get('all') is True:
            return json.dumps(scope)
        for field in ('machine_ids', 'groups'):
            ids = scope.get(field)
            if isinstance(ids, list) and all(isinstance(x, str) and x for x in ids):
                return json.dumps({field: list(dict.fromkeys(ids))})
    raise HTTPException(400, 'Choose where to send this secret.')


async def refresh_known():
    _KNOWN.clear()
    try:
        for row in await db.all('SELECT value_enc FROM secrets'):
            try:
                _KNOWN.add(decrypt_text(row['value_enc']))
            except Exception:
                pass
    except Exception:
        pass
    return _KNOWN


def mask_known(text):
    return mask_secret_text(str(text), _KNOWN)


def mask_secret_text(text, values):
    if isinstance(values, dict):
        values = values.values()
    for value in sorted({v for v in values if isinstance(v, str) and v}, key=len, reverse=True):
        text = text.replace(value, '••••')
    return text


async def save(key, value, scope):
    try:
        key = validate_key(key)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if not isinstance(value, str) or not value or '\x00' in value:
        raise HTTPException(400, 'Enter a value.')
    encoded_scope = scope_json(scope)
    now = time.time()
    existing = await db.one('SELECT id FROM secrets WHERE key=?', key)
    enc = encrypt_text(value)
    if existing:
        await db.execute('UPDATE secrets SET value_enc=?, scope=?, updated_at=? WHERE id=?', enc, encoded_scope, now, existing['id'])
        sid = existing['id']
    else:
        sid = uuid.uuid4().hex
        await db.execute('INSERT INTO secrets(id,key,value_enc,scope,created_at,updated_at) VALUES(?,?,?,?,?,?)',
                         sid, key, enc, encoded_scope, now, now)
    _KNOWN.add(value)
    return {'id': sid, 'key': key}


async def get(key):
    row = await db.one('SELECT value_enc FROM secrets WHERE key=?', str(key).upper())
    return decrypt_text(row['value_enc']) if row else None


async def list_masked():
    rows = await db.all('SELECT id,key,value_enc,scope,created_at,updated_at FROM secrets ORDER BY key')
    out = []
    for row in rows:
        value = decrypt_text(row.pop('value_enc'))
        row['masked'] = '••••••••' + (value[-4:] if len(value) > 4 else '')
        row['scope'] = json.loads(row['scope'])
        out.append(row)
    return out


async def for_machine(machine):
    env = {}
    for row in await db.all('SELECT key,scope,value_enc FROM secrets'):
        try:
            scope = json.loads(row['scope'])
        except Exception:
            continue
        if matches(scope, machine):
            env[row['key']] = decrypt_text(row['value_enc'])
    return env


async def delete(id):
    await db.execute('DELETE FROM secrets WHERE id=?', id)
    await refresh_known()
    return {'ok': True}


@router.get('')
async def list_route():
    return await list_masked()


@router.post('')
async def create(body: dict):
    return await save(body.get('key'), body.get('value'), body.get('scope'))


@router.patch('/{id}')
async def update(id: str, body: dict):
    row = await db.one('SELECT * FROM secrets WHERE id=?', id)
    if not row:
        raise HTTPException(404, 'Secret not found.')
    value = body['value'] if body.get('value') not in (None, '') else decrypt_text(row['value_enc'])
    return await save(row['key'], value, body.get('scope', json.loads(row['scope'])))


@router.delete('/{id}')
async def delete_route(id: str):
    return await delete(id)
