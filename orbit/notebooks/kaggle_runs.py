"""Kaggle notebook runs through the official Kaggle CLI (API credentials only)."""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
import psutil
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from orbit import config, db, library, secrets_store

router = APIRouter()
ACCOUNT = '/api/accounts/kaggle'
RUNS = '/api/notebooks/runs'
ACCELERATORS = ('None', 'CPU', 'T4 ×2', 'P100', 'L4 ×4')
shapes = {'None': False, 'CPU': False, 'T4 ×2': True, 'P100': True, 'L4 ×4': True}
_sleep = asyncio.sleep
POLL_INTERVAL = 15
tasks = {}


def credentials():
    return config.ROOT / 'kaggle/kaggle.json'


def login():
    try:
        return json.loads(secrets_store.decrypt_text(credentials().read_text()))
    except Exception:
        return {}


def binary():
    return os.getenv('ORBIT_KAGGLE_BIN') or str(Path(sys.executable).with_name('kaggle'))


@router.get(ACCOUNT)
async def account():
    data = login()
    user = data.get('username')
    return {'connected': bool(user and data.get('key')), 'username': user or None, 'state': 'connected' if user else 'none'}


@router.post(ACCOUNT)
async def connect(body: dict):
    try:
        if body.get('path'):
            data = json.loads(Path(body['path']).expanduser().read_bytes())
        else:
            data = {'username': body.get('username'), 'key': body.get('key')}
        user, key = data['username'], data['key']
        if not isinstance(user, str) or not re.fullmatch(r'[a-zA-Z0-9_-]+', user) or not isinstance(key, str) or not key.strip():
            raise ValueError
    except Exception:
        raise HTTPException(400, 'Choose a kaggle.json file with username and key.') from None
    p = credentials()
    p.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=p.parent, delete=False) as f:
        f.write(secrets_store.encrypt_text(json.dumps({'username': user, 'key': key.strip()})).encode())
        tmp = f.name
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    p.chmod(0o600)
    return await account()


@router.delete(ACCOUNT)
async def disconnect():
    credentials().unlink(missing_ok=True)
    return {'connected': False}


def prepare(folder, run, code):
    def cell(src):
        return {'cell_type': 'code', 'execution_count': None, 'metadata': {}, 'outputs': [], 'source': [src]}
    cells = [cell('%%writefile /kaggle/working/run.py\n' + code), cell('!python /kaggle/working/run.py')]
    (folder / 'notebook.ipynb').write_text(json.dumps({'nbformat': 4, 'nbformat_minor': 4, 'metadata': {}, 'cells': cells}))
    meta = {
        'id': run['kernel_ref'], 'title': run['title'], 'code_file': 'notebook.ipynb', 'language': 'python',
        'kernel_type': 'notebook', 'is_private': True, 'enable_gpu': bool(shapes.get(run['accelerator'], False)),
        'enable_internet': True, 'dataset_sources': [],
    }
    (folder / 'kernel-metadata.json').write_text(json.dumps(meta))
    return meta


def cli(owner, *args):
    data = login()
    if data.get('username') != owner:
        raise RuntimeError('Connect Kaggle in Settings.')
    with tempfile.TemporaryDirectory() as tmp:
        env = {'PATH': os.environ.get('PATH', ''), 'HOME': tmp, 'KAGGLE_CONFIG_DIR': tmp,
               'KAGGLE_USERNAME': owner, 'KAGGLE_KEY': data['key'], 'PYTHONIOENCODING': 'utf-8'}
        proc = subprocess.run([binary(), 'kernels', *args], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=3600)
        if proc.returncode:
            raise RuntimeError('Kaggle API call failed. Check your Kaggle connection and try again.')
        return proc.stdout


def status(text):
    s = text.lower()
    if any(word in s for word in ('error', 'cancel', 'fail')):
        return 'error'
    if 'complete' in s:
        return 'complete'
    if 'queued' in s or 'running' in s:
        return 'running'
    raise ValueError('Unknown Kaggle status')


def slug(title):
    base = re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:40] or 'run'
    return 'orbit-' + base + '-' + uuid.uuid4().hex[:5]


async def collect(run):
    folder = Path(run['outputs_dir'])
    folder.mkdir(exist_ok=True, parents=True)
    ref = run['kernel_ref']
    await asyncio.to_thread(cli, ref.split('/')[0], 'output', ref, '-p', str(folder))


async def watch(run, code):
    rid, ref = run['id'], run['kernel_ref']
    owner = ref.split('/')[0]
    result, message = 'error', 'Kaggle run failed. Open it on Kaggle to see the error.'
    try:
        if code is not None:
            with tempfile.TemporaryDirectory() as tmp:
                prepare(Path(tmp), run, code)
                await asyncio.to_thread(cli, owner, 'push', '-p', tmp)
        while True:
            await _sleep(POLL_INTERVAL)
            result = status(await asyncio.to_thread(cli, owner, 'status', ref))
            if result != 'running':
                break
            await db.execute("UPDATE kaggle_runs SET status='running', message=? WHERE id=?", 'Run in progress on Kaggle.', rid)
        if result == 'complete':
            message = 'Outputs downloaded.'
            try:
                await collect(run)
            except Exception:
                message = 'Run complete. Could not download outputs; try Download outputs.'
        else:
            message = 'Run ended with an error on Kaggle. Open it on Kaggle for the log.'
    except asyncio.CancelledError:
        return
    except Exception as exc:
        result, message = 'error', secrets_store.mask_known(str(exc) or 'Kaggle call failed. Check Settings.')
    await db.execute('UPDATE kaggle_runs SET status=?, message=?, ended_at=? WHERE id=?', result, message, time.time(), rid)


def schedule(run, code=None):
    rid = run['id']
    task = asyncio.create_task(watch(run, code))
    tasks[rid] = task

    def done(_):
        if tasks.get(rid) is task:
            tasks.pop(rid, None)
    task.add_done_callback(done)
    return task


async def resume():
    for run in await db.all("SELECT * FROM kaggle_runs WHERE status IN ('queued','running')"):
        if run['id'] not in tasks:
            schedule(run)


@router.get(RUNS)
async def runs():
    return await db.all('SELECT * FROM kaggle_runs ORDER BY started_at DESC')


@router.post(RUNS)
async def start(body: dict):
    owner = login().get('username')
    if not owner:
        raise HTTPException(409, 'Connect Kaggle in Settings')
    script = await db.one('SELECT * FROM scripts WHERE id=?', body.get('script_id'))
    title = str(body.get('title') or '').strip()
    acc = body.get('accelerator', 'None') or 'None'
    if not script or not title or acc not in shapes:
        raise HTTPException(400, 'Choose a title, a script and an accelerator.')
    rid = uuid.uuid4().hex
    run = {'id': rid, 'title': title[:100], 'kernel_ref': owner + '/' + slug(title), 'accelerator': acc,
           'script_id': script['id'], 'status': 'queued', 'started_at': time.time(), 'ended_at': None,
           'outputs_dir': str(config.ROOT / 'notebooks' / rid), 'message': 'Pushing notebook to Kaggle…'}
    await db.execute('INSERT INTO kaggle_runs(id,title,kernel_ref,accelerator,script_id,status,started_at,ended_at,outputs_dir,message) VALUES(?,?,?,?,?,?,?,?,?,?)',
                     *run.values())
    schedule(run, script['code'])
    return run


async def lookup(rid):
    run = await db.one('SELECT * FROM kaggle_runs WHERE id=?', rid)
    if not run:
        raise HTTPException(404, 'No such run.')
    return run


@router.delete(RUNS + '/{rid}')
async def remove(rid):
    run = await lookup(rid)
    task = tasks.pop(rid, None)
    if task and not task.done():
        task.cancel()
    await asyncio.to_thread(shutil.rmtree, run['outputs_dir'], True)
    await db.execute('DELETE FROM kaggle_runs WHERE id=?', rid)
    return {'ok': True}


OUT = RUNS + '/{rid}/outputs'


@router.post(OUT)
async def retry(rid):
    run = await lookup(rid)
    try:
        await collect(run)
    except Exception as exc:
        raise HTTPException(502, secrets_store.mask_known(str(exc))) from None
    await db.execute('UPDATE kaggle_runs SET message=? WHERE id=?', 'Outputs downloaded.', rid)
    return {'ok': True}


@router.get(OUT)
async def outputs(rid):
    run = await lookup(rid)
    root = Path(run['outputs_dir'])
    if not root.is_dir():
        return []
    return [{'name': p.relative_to(root).as_posix(), 'size': p.stat().st_size} for p in sorted(root.rglob('*')) if p.is_file() and not p.is_symlink()]


async def output(rid, name):
    run = await lookup(rid)
    root = Path(run['outputs_dir']).resolve()
    p = (root / name).resolve()
    if not p.is_relative_to(root) or not p.is_file():
        raise HTTPException(404, 'No such output.')
    return p


@router.get(OUT + '/{name:path}/download')
async def download(rid, name):
    p = await output(rid, name)
    return FileResponse(p, filename=p.name)


@router.post(OUT + '/{name:path}/save')
async def save(rid, name):
    p = await output(rid, name)
    try:
        return await library.add(p, p.name)
    except HTTPException as exc:
        if exc.status_code == 409:
            raise HTTPException(409, 'A Data item with that name already exists. Rename it on the Data page first.') from None
        raise
