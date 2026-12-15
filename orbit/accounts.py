"""RunPod account key (encrypted) and Kaggle account summary."""
import json
import time
from . import config, db, secrets_store
from .providers import runpod


async def runpod_key():
    row = await db.one("SELECT value FROM settings WHERE key='runpod_key_enc'")
    if not row or not row.get('value'):
        return None
    try:
        return secrets_store.decrypt_text(row['value'])
    except Exception:
        return None


async def save_runpod_key(api_key):
    key = str(api_key or '').strip()
    if not key:
        raise ValueError('Enter a RunPod API key.')
    if len(key) < 8 or len(key) > 512 or any(c.isspace() for c in key):
        raise ValueError('That does not look like a RunPod API key.')
    await db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('runpod_key_enc',?)", secrets_store.encrypt_text(key))
    result = await runpod.check(key)
    await db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('runpod_check',?)", json.dumps(result | {'checked_at': time.time()}))
    return result


async def delete_runpod_key():
    await db.execute("DELETE FROM settings WHERE key IN ('runpod_key_enc','runpod_check')")


async def kaggle_account():
    from .notebooks import kaggle_runs
    return await kaggle_runs.account()


async def runpod_account():
    key = await runpod_key()
    pub = config.public_key()
    if not key:
        return {'status': 'none', 'connected': False, 'public_key': pub, 'error': None}
    cached = await db.one("SELECT value FROM settings WHERE key='runpod_check'")
    try:
        state = json.loads(cached['value']) if cached else {'status': 'ready'}
    except Exception:
        state = {'status': 'ready'}
    return {'status': state.get('status', 'ready'), 'connected': state.get('status') == 'ready',
            'error': state.get('error'), 'http_status': state.get('http_status'), 'public_key': pub}


async def status():
    k = await kaggle_account()
    r = await runpod_account()
    return {'kaggle': k, 'runpod': r}
