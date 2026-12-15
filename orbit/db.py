"""SQLite storage (WAL). Each helper opens a short-lived connection."""
import time
from pathlib import Path
import aiosqlite
from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS machines(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, provider TEXT NOT NULL, grp TEXT DEFAULT 'Default',
 accelerator TEXT, status TEXT DEFAULT 'stopped', status_text TEXT, gpu_name TEXT, gpu_total_mb REAL,
 work_dir TEXT, provider_ref TEXT, meta TEXT DEFAULT '{}', created_at REAL, last_seen_at REAL, notes TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS secrets(id TEXT PRIMARY KEY, key TEXT UNIQUE, value_enc BLOB, scope TEXT, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS data_items(id TEXT PRIMARY KEY, name TEXT UNIQUE, kind TEXT CHECK(kind IN ('file','folder')), path TEXT, size_bytes INTEGER, sha256 TEXT, description TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS machine_data(machine_id TEXT, data_id TEXT, dest TEXT, PRIMARY KEY(machine_id, data_id));
CREATE TABLE IF NOT EXISTS scripts(id TEXT PRIMARY KEY, name TEXT, code TEXT, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS kaggle_runs(id TEXT PRIMARY KEY, title TEXT, kernel_ref TEXT, accelerator TEXT, script_id TEXT, status TEXT, started_at REAL, ended_at REAL, outputs_dir TEXT, message TEXT);
CREATE TABLE IF NOT EXISTS colab_links(id TEXT PRIMARY KEY, title TEXT, url TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, machine_id TEXT, ts REAL, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY, machine_id TEXT, name TEXT, path TEXT, size_bytes INTEGER, created_at REAL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""

HELLO = '''"""Hello from Orbit. Prints GPU information when PyTorch is installed."""
import os
try:
    import torch
    if torch.cuda.is_available():
        print("GPU:", torch.cuda.get_device_name(0))
        print("CUDA:", torch.version.cuda)
        print("VRAM MB:", int(torch.cuda.get_device_properties(0).total_memory / 1048576))
    else:
        print("No CUDA GPU visible to PyTorch.")
except ImportError:
    print("PyTorch is not installed. This machine is ready for other work.")
print("Hello from", os.uname().nodename)
'''


def _path():
    return Path(config.DB)


async def connect():
    conn = await aiosqlite.connect(_path())
    conn.row_factory = aiosqlite.Row
    await conn.execute('PRAGMA busy_timeout=5000')
    return conn


async def init_db():
    _path().parent.mkdir(parents=True, exist_ok=True)
    conn = await connect()
    try:
        await conn.executescript(SCHEMA)
        await conn.execute('PRAGMA journal_mode=WAL')
        now = time.time()
        cur = await conn.execute('SELECT COUNT(*) FROM scripts')
        if (await cur.fetchone())[0] == 0:
            await conn.execute('INSERT INTO scripts(id,name,code,created_at,updated_at) VALUES(?,?,?,?,?)',
                               ('hello', 'hello.py', HELLO, now, now))
        await conn.commit()
    finally:
        await conn.close()


async def one(sql, *args):
    conn = await connect()
    try:
        cur = await conn.execute(sql, args)
        row = await cur.fetchone()
        return dict(row) if row else None
    finally:
        await conn.close()


async def all(sql, *args):
    conn = await connect()
    try:
        cur = await conn.execute(sql, args)
        return [dict(row) for row in await cur.fetchall()]
    finally:
        await conn.close()


async def execute(sql, *args):
    conn = await connect()
    try:
        cur = await conn.execute(sql, args)
        await conn.commit()
        return cur.lastrowid
    finally:
        await conn.close()
