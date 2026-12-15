"""Masked events, persisted in SQLite and pushed to open dashboards."""
import asyncio
import time
from . import db, secrets_store

_queues = set()
_recent = []


def subscribe():
    q = asyncio.Queue(maxsize=500)
    _queues.add(q)
    return q


def unsubscribe(q):
    _queues.discard(q)


async def emit(kind, text='', machine_id=None, persist=True, **extra):
    text = secrets_store.mask_known(str(text))
    event = dict(kind=kind, machine_id=machine_id, text=text, ts=time.time(), **extra)
    if persist:
        try:
            await db.execute('INSERT INTO events(machine_id,ts,kind,text) VALUES(?,?,?,?)', machine_id, event['ts'], kind, text[:4000])
        except Exception:
            pass
    for q in list(_queues):
        try:
            q.put_nowait(event)
        except Exception:
            pass
    return event


async def log(machine_id, kind, text):
    return await emit(kind, text, machine_id)


async def listing(machine_id=None, limit=200):
    if machine_id:
        rows = await db.all('SELECT * FROM events WHERE machine_id=? ORDER BY ts DESC, id DESC LIMIT ?', machine_id, limit)
    else:
        rows = await db.all('SELECT * FROM events ORDER BY ts DESC, id DESC LIMIT ?', limit)
    return list(reversed(rows))
