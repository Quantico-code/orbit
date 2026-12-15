"""Orbit's local FastAPI app. It binds to 127.0.0.1 only."""
import asyncio
import contextlib
import json
import math
import mimetypes
import os
import re
import shutil
import subprocess
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, accounts, browser, config, cost, db, events, library, machines, secrets_store
from .notebooks import colab_links, kaggle_runs
from .providers import runpod
from .ssh_link import CHANGED, test_connection as ssh_test_connection

log = None


@asynccontextmanager
async def lifespan(app):
    config.ensure()
    await db.init_db()
    await secrets_store.refresh_known()
    machines.start_cost_loop()
    await kaggle_runs.resume()
    yield
    await machines.stop_all()


app = FastAPI(title='Orbit', version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)

LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1'}

def _host_name(value):
    try:
        return (urlsplit('//' + (value or '').strip()).hostname or '').lower()
    except ValueError:
        return ''

def _trusted_host(request_or_ws):
    return _host_name(request_or_ws.headers.get('host', '')) in LOOPBACK_HOSTS

def _trusted_origin(origin):
    try:
        parsed = urlsplit(origin)
        port = parsed.port
    except ValueError:
        return False
    return parsed.scheme == 'http' and (parsed.hostname or '').lower() in LOOPBACK_HOSTS and port == config.PORT

def _trusted_ws(ws):
    if not _trusted_host(ws):
        return False
    origin = ws.headers.get('origin')
    return not origin or _trusted_origin(origin)

@app.middleware('http')
async def loopback_trust(request, call_next):
    if not _trusted_host(request):
        return JSONResponse({'detail': 'Orbit accepts loopback requests only.'}, status_code=400)
    if request.method not in ('GET', 'HEAD', 'OPTIONS'):
        origin = request.headers.get('origin')
        if origin and not _trusted_origin(origin):
            return JSONResponse({'detail': 'This request came from an untrusted page.'}, status_code=403)
    return await call_next(request)

app.include_router(secrets_store.router)
app.include_router(library.router)
app.include_router(kaggle_runs.router)
app.include_router(colab_links.router)
app.mount('/static', StaticFiles(directory=str(config.STATIC)), name='static')


def fail(exc, status=502):
    if isinstance(exc, HTTPException):
        raise exc
    text = secrets_store.mask_known(str(exc) or 'The request failed.')
    if text.startswith('Machine not found'):
        status = 404
    elif text.startswith('Connect RunPod') or text.startswith('This machine is not connected'):
        status = 400
    raise HTTPException(status_code=status, detail=text)


def clean_name(value, field='name'):
    value = str(value or '').strip()
    if not value:
        raise HTTPException(400, f'Enter a {field}.')
    if len(value) > 100:
        raise HTTPException(400, f'The {field} is too long.')
    return value


async def setting(key, default=None):
    row = await db.one('SELECT value FROM settings WHERE key=?', key)
    return row['value'] if row else default


async def machine_row(mid):
    row = await db.one('SELECT * FROM machines WHERE id=?', mid)
    if not row:
        raise HTTPException(404, 'Machine not found.')
    return machines.parse(row)


async def machine_detail(mid):
    machine = await machine_row(mid)
    data = machines.public(machine)
    links = await db.all('SELECT d.id,d.name,d.size_bytes,m.dest FROM machine_data m JOIN data_items d ON d.id=m.data_id WHERE m.machine_id=? ORDER BY d.name', mid)
    data['attached_data'] = links
    data['events_count'] = (await db.one('SELECT COUNT(*) AS n FROM events WHERE machine_id=?', mid))['n']
    return data


@app.get('/')
async def index():
    return FileResponse(config.STATIC / 'index.html', headers={'Cache-Control': 'no-store'})


@app.get('/api/status')
async def status():
    rows = await db.all('SELECT status, COUNT(*) AS n FROM machines GROUP BY status')
    counts = {row['status']: row['n'] for row in rows}
    counts['total'] = sum(counts.values())
    active = await db.one("SELECT COUNT(*) AS n FROM kaggle_runs WHERE status IN ('queued','running')")
    return {'version': __version__, 'accounts': await accounts.status(), 'machines': counts, 'notebook_runs_active': active['n']}


# ---------------------------------------------------------------- accounts
@app.get('/api/accounts/runpod')
async def get_runpod_account():
    return await accounts.runpod_account()


@app.post('/api/accounts/runpod')
async def save_runpod_account(body: dict):
    try:
        result = await accounts.save_runpod_key(body.get('api_key'))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return {'status': result.get('status'), 'connected': result.get('status') == 'ready', 'error': result.get('error'),
            'http_status': result.get('http_status'), 'public_key': config.public_key()}


@app.delete('/api/accounts/runpod')
async def delete_runpod_account():
    await accounts.delete_runpod_key()
    return await accounts.runpod_account()


@app.get('/api/runpod/gpus')
async def runpod_gpus():
    key = await accounts.runpod_key()
    result = await runpod.list_gpus(key)
    if not key:
        result['error'] = 'Save a RunPod API key to see live prices. These are approximate prices.'
    return result


# ---------------------------------------------------------------- settings
@app.get('/api/settings')
async def get_settings():
    used = await db.one('SELECT COALESCE(SUM(size_bytes),0) AS n FROM data_items')
    free = shutil.disk_usage(config.ROOT).free
    return {
        'default_group': await setting('default_group', 'Default'),
        'snapshot_prefix': await setting('snapshot_prefix', 'orbit-snapshot'),
        'root': str(config.ROOT), 'library': str(config.LIBRARY), 'snapshots': str(config.SNAPSHOTS), 'exports': str(config.EXPORTS),
        'kaggle_runs': str(config.NOTEBOOKS), 'library_size': used['n'], 'free': free, 'version': __version__,
    }


@app.patch('/api/settings')
async def patch_settings(body: dict):
    if 'default_group' in body:
        value = clean_name(body['default_group'], 'default group')
        await db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('default_group',?)", value)
    if 'snapshot_prefix' in body:
        value = str(body['snapshot_prefix'] or '').strip()
        if not re.fullmatch(r'[A-Za-z0-9_.-]{1,40}', value):
            raise HTTPException(400, 'Use 1–40 letters, digits, dots, dashes or underscores for the snapshot name.')
        await db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('snapshot_prefix',?)", value)
    return await get_settings()


@app.post('/api/settings/reveal')
async def reveal_data():
    subprocess.Popen(['open', str(config.ROOT)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {'ok': True}


@app.post('/api/pick-file')
async def pick_file(body: dict = None):
    """Open the macOS file picker on this laptop and return only the chosen path."""
    body = body or {}
    prompt = 'Choose kaggle.json' if body.get('kind') == 'kaggle' else 'Choose SSH private key file'
    try:
        proc = await asyncio.create_subprocess_exec(
            'osascript', '-e', f'POSIX path of (choose file with prompt "{prompt}")',
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), 300)
    except Exception:
        raise HTTPException(400, 'The file picker is not available here. Type the path instead.') from None
    if proc.returncode != 0 or not out.strip():
        if b'User canceled' in err or b'-128' in err:
            raise HTTPException(400, 'No file chosen.')
        raise HTTPException(400, 'The file picker is not available here. Type the path instead.')
    return {'path': out.decode(errors='replace').strip()}


# ---------------------------------------------------------------- SSH forms
def ssh_meta_from_form(body, existing=None, for_save=False):
    meta = dict(existing or {})
    host = str(body.get('host', meta.get('ssh_host', '')) or '').strip()
    user = str(body.get('user', meta.get('ssh_user', '')) or '').strip()
    try:
        port = int(body.get('port', meta.get('ssh_port', 22)) or 22)
    except (TypeError, ValueError):
        raise HTTPException(400, 'The SSH port must be a number between 1 and 65535.') from None
    if not host:
        raise HTTPException(400, 'Enter the machine host name or IP address.')
    if not user:
        raise HTTPException(400, 'Enter the SSH user name.')
    if not 1 <= port <= 65535:
        raise HTTPException(400, 'The SSH port must be a number between 1 and 65535.')
    if any(c.isspace() for c in host) or any(c.isspace() for c in user):
        raise HTTPException(400, 'The host and user must not contain spaces.')
    auth = body.get('auth')
    if auth not in ('key', 'password'):
        if 'password' in body:
            auth = 'password'
        elif existing and existing.get('has_password'):
            auth = 'password'
        else:
            auth = 'key'
    meta.update(ssh_host=host, ssh_port=port, ssh_user=user, auth=auth)
    if auth == 'password':
        if 'password' in body and body.get('password') is not None:
            password = str(body.get('password') or '')
            if for_save:
                if not password:
                    raise HTTPException(400, 'Enter the SSH password.')
                meta['password_enc'] = secrets_store.encrypt_text(password)
                meta['has_password'] = True
                meta.pop('key_file', None)
            elif password:
                meta['password'] = password
            elif existing and existing.get('password_enc'):
                meta['password_enc'] = existing['password_enc']
            else:
                raise HTTPException(400, 'Enter the SSH password.')
        elif existing and (existing.get('password_enc') or existing.get('password')):
            meta.setdefault('password_enc', existing.get('password_enc')) if existing.get('password_enc') else None
        else:
            raise HTTPException(400, 'Enter the SSH password.')
    else:
        key_file = str(body.get('key_file', meta.get('key_file') or '~/.ssh/id_ed25519') or '~/.ssh/id_ed25519')
        meta['key_file'] = str(Path(key_file).expanduser())
        meta['has_password'] = False
        meta.pop('password_enc', None)
    if 'host_fingerprint' in existing if existing else False:
        meta['host_fingerprint'] = existing['host_fingerprint']
    elif not existing or not existing.get('host_fingerprint'):
        meta.pop('host_fingerprint', None) if not existing else None
    return meta


def ssh_meta_for_connect(meta):
    out = {'ssh_host': meta.get('ssh_host'), 'ssh_port': meta.get('ssh_port', 22), 'ssh_user': meta.get('ssh_user')}
    for key in ('key_file', 'password_enc', 'password', 'host_fingerprint'):
        if key in meta:
            out[key] = meta[key]
    return out


@app.post('/api/machines/test-connection')
async def test_connection_new(body: dict):
    meta = ssh_meta_from_form(body)
    result = await ssh_test_connection(meta)
    return {'ok': result.get('ok'), 'message': result.get('message')}


@app.post('/api/machines/{mid}/test-connection')
async def test_connection_existing(mid: str):
    machine = await machine_row(mid)
    if machine['provider'] != 'ssh' and machine['provider'] != 'runpod':
        raise HTTPException(400, 'Only SSH and RunPod machines have SSH connections.')
    if machine['provider'] == 'runpod' and not machine['meta'].get('ssh_host'):
        raise HTTPException(400, 'This pod has no SSH address yet.')
    result = await ssh_test_connection(ssh_meta_for_connect(machine['meta']))
    return {'ok': result.get('ok'), 'message': result.get('message')}


# ---------------------------------------------------------------- machine CRUD
async def prepare_initial_data(data_ids):
    links, seen = [], set()
    for did in data_ids or []:
        item = await db.one('SELECT id,name FROM data_items WHERE id=?', did)
        if not item:
            raise HTTPException(400, 'One of the chosen data items no longer exists.')
        dest = library.dest(item['name'])
        if dest in seen:
            raise HTTPException(409, 'Two chosen data items would use the same input folder name.')
        seen.add(dest)
        links.append((did, dest))
    return links


async def attach_initial_data(mid, links):
    for did, dest in links:
        await db.execute('INSERT INTO machine_data(machine_id,data_id,dest) VALUES(?,?,?)', mid, did, dest)


@app.get('/api/machines')
async def list_machines():
    rows = await db.all('SELECT * FROM machines ORDER BY created_at')
    return [machines.public(machines.parse(row)) for row in rows]


@app.post('/api/machines')
async def create_machine(body: dict):
    provider = body.get('provider')
    if provider not in ('demo', 'ssh', 'runpod'):
        raise HTTPException(400, 'Choose a machine provider.')
    name = str(body.get('name') or '').strip() or {'demo': 'Demo machine', 'ssh': 'SSH machine', 'runpod': 'RunPod GPU'}[provider]
    name = clean_name(name)
    grp = str(body.get('group') or body.get('grp') or await setting('default_group', 'Default')).strip() or 'Default'
    data_links = await prepare_initial_data(body.get('data_ids'))
    mid = uuid.uuid4().hex
    now = time.time()
    meta, provider_ref, work_dir = {}, None, '~/orbit/work'
    gpu_name, gpu_total_mb, accelerator = None, None, None
    status_text = 'Preparing…'
    created_pod, pod_key = False, None
    if provider == 'demo':
        work_dir = str(config.ROOT / 'demo-work')
        status_text = 'Starting the demo agent on this laptop…'
    elif provider == 'ssh':
        meta = ssh_meta_from_form(body, for_save=True)
        status_text = 'Connecting over SSH…'
    else:
        key = await accounts.runpod_key()
        if not key:
            raise HTTPException(400, 'Connect RunPod in Settings → Accounts first.')
        if body.get('price_ack') is not True:
            raise HTTPException(400, 'Confirm the hourly price before creating the pod.')
        try:
            disk = int(body.get('disk_gb') or 40)
        except (TypeError, ValueError):
            raise HTTPException(400, 'Container disk must be a whole number between 20 and 200 GB.') from None
        if not 20 <= disk <= 200:
            raise HTTPException(400, 'Container disk must be between 20 and 200 GB.')
        gpu_id = str(body.get('gpu_id') or 'any')
        listing = await runpod.list_gpus(key)
        is_any = gpu_id in ('any', 'any available')
        gpu = None if is_any else next((g for g in listing.get('gpus', []) if gpu_id in (g.get('id'), g.get('name'))), None)
        if not is_any and gpu is None:
            raise HTTPException(400, 'Choose a supported GPU.')
        price = listing.get('any_price') if is_any else gpu.get('price')
        try:
            price = float(price)
        except (TypeError, ValueError):
            raise HTTPException(400, 'RunPod did not return a valid hourly price. Try again.') from None
        if not math.isfinite(price) or price <= 0:
            raise HTTPException(400, 'RunPod did not return a valid hourly price. Try again.')
        try:
            pod = await runpod.create_pod(key, name, gpu_id, disk, config.public_key())
        except Exception as exc:
            raise HTTPException(502, secrets_store.mask_known(str(exc))) from None
        provider_ref = str(pod.get('id'))
        created_pod, pod_key = True, key
        meta = {'pod_hourly': round(price, 4), 'gpu_id': gpu_id, 'disk_gb': disk, 'pod_id': provider_ref,
                'ssh_user': 'root', 'ssh_port': 22, 'key_file': str(config.SSH / 'orbit_ed25519'), 'cost_seconds': 0}
        host, port, _, _ = runpod.pod_network(pod)
        if host:
            meta['ssh_host'] = str(host)
        if port:
            meta['ssh_port'] = int(port)
        if is_any:
            gpu_name = accelerator = 'GPU'
        else:
            gpu_name = gpu.get('name') or gpu_id
            accelerator = gpu_name
        status_text = 'Creating pod on RunPod…'
    try:
        await db.execute('''INSERT INTO machines(id,name,provider,grp,accelerator,status,status_text,gpu_name,gpu_total_mb,work_dir,provider_ref,meta,created_at,last_seen_at,notes)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            mid, name, provider, grp, accelerator, 'starting', status_text, gpu_name, gpu_total_mb, work_dir,
            provider_ref, json.dumps(meta), now, now, str(body.get('notes') or ''))
        await attach_initial_data(mid, data_links)
        await events.log(mid, 'status', f'Created {provider} machine "{name}"')
        await machines.launch(mid, resume=False)
    except Exception as exc:
        cleanup_error = None
        if created_pod:
            try:
                await runpod.delete_pod(pod_key, provider_ref)
            except Exception as delete_exc:
                cleanup_error = secrets_store.mask_known(str(delete_exc) or 'delete failed')
        with contextlib.suppress(Exception):
            await db.execute('DELETE FROM machine_data WHERE machine_id=?', mid)
            await db.execute('DELETE FROM machines WHERE id=?', mid)
        if cleanup_error:
            raise HTTPException(502, f'Could not finish creating the machine, and RunPod pod {provider_ref} may still be billing. Delete it in the RunPod console. ({cleanup_error})') from None
        if isinstance(exc, HTTPException):
            raise
        fail(exc)
    return await machine_detail(mid)


@app.get('/api/machines/{mid}')
async def get_machine(mid: str):
    return await machine_detail(mid)


@app.patch('/api/machines/{mid}')
async def update_machine(mid: str, body: dict):
    machine = await machine_row(mid)
    name = clean_name(body.get('name', machine['name']))
    grp = str(body.get('group', body.get('grp', machine.get('grp') or 'Default')) or 'Default').strip() or 'Default'
    notes = str(body.get('notes', machine.get('notes') or ''))[:4000]
    await db.execute('UPDATE machines SET name=?, grp=?, notes=? WHERE id=?', name, grp, notes, mid)
    if mid in machines._providers:
        live = machines._providers[mid].machine
        live.update(name=name, grp=grp, notes=notes)
    return await machine_detail(mid)


@app.delete('/api/machines/{mid}')
async def remove_machine(mid: str):
    machine = await machine_row(mid)
    try:
        await machines.delete_machine(mid)
    except Exception as exc:
        fail(exc)
    await events.emit('machine_deleted', machine['name'], mid, persist=False)
    return {'ok': True}


@app.post('/api/machines/{mid}/start')
async def start_machine(mid: str):
    await machine_row(mid)
    try:
        await machines.start_machine(mid)
    except Exception as exc:
        fail(exc)
    return await machine_detail(mid)


@app.post('/api/machines/{mid}/stop')
async def stop_machine(mid: str):
    await machine_row(mid)
    try:
        await machines.stop_machine(mid)
    except Exception as exc:
        fail(exc)
    return await machine_detail(mid)


@app.post('/api/machines/{mid}/restart')
async def restart_machine(mid: str):
    await machine_row(mid)
    try:
        await machines.restart_machine(mid)
    except Exception as exc:
        fail(exc)
    return await machine_detail(mid)


@app.post('/api/machines/{mid}/push-secrets')
async def push_machine_secrets(mid: str):
    await machine_row(mid)
    try:
        return await machines.push_secrets(mid)
    except Exception as exc:
        fail(exc)


@app.post('/api/machines/{mid}/push-data')
async def push_machine_data(mid: str):
    await machine_row(mid)
    try:
        return await machines.push_data(mid)
    except Exception as exc:
        fail(exc)


# ---------------------------------------------------------------- agent calls
async def agent_call(mid, method, *args, **kwargs):
    try:
        client = await machines.client_for(mid)
        return await getattr(client, method)(*args, **kwargs)
    except Exception as exc:
        fail(exc)


@app.post('/api/machines/{mid}/exec')
async def machine_exec(mid: str, body: dict):
    await machine_row(mid)
    return await agent_call(mid, 'exec', body.get('cmd', ''), cwd=body.get('cwd'), timeout_s=body.get('timeout_s', 120), use_secrets=body.get('use_secrets', True))


@app.post('/api/machines/{mid}/jobs')
async def machine_job_start(mid: str, body: dict):
    await machine_row(mid)
    result = await agent_call(mid, 'start_job', body.get('cmd', ''), cwd=body.get('cwd'), timeout_s=body.get('timeout_s', 600), use_secrets=body.get('use_secrets', True))
    return {'job_id': result['job_id']} if isinstance(result, dict) and 'job_id' in result else result


@app.get('/api/machines/{mid}/jobs/{job_id}')
async def machine_job_get(mid: str, job_id: str):
    await machine_row(mid)
    return await agent_call(mid, 'job', job_id)


@app.post('/api/machines/{mid}/jobs/{job_id}/stop')
async def machine_job_stop(mid: str, job_id: str):
    await machine_row(mid)
    return await agent_call(mid, 'job_stop', job_id)


@app.get('/api/machines/{mid}/sys')
async def machine_sys(mid: str):
    await machine_row(mid)
    info = await agent_call(mid, 'sys')
    if mid in machines._providers:
        machine = machines._providers[mid].machine
        if info.get('work_dir') and machine.get('work_dir') != info['work_dir']:
            machine['work_dir'] = info['work_dir']
            with contextlib.suppress(Exception):
                await machines.save(machine)
    return info


@app.post('/api/machines/{mid}/pip')
async def machine_pip(mid: str, body: dict):
    await machine_row(mid)
    return await agent_call(mid, 'pip', body.get('packages', []))


@app.get('/api/machines/{mid}/procs')
async def machine_procs(mid: str):
    await machine_row(mid)
    return await agent_call(mid, 'procs')


@app.post('/api/machines/{mid}/kill')
async def machine_kill(mid: str, body: dict):
    await machine_row(mid)
    return await agent_call(mid, 'kill', body.get('pid'))


# ---------------------------------------------------------------- files
@app.get('/api/machines/{mid}/files')
async def machine_files(mid: str, path: str = '.'):
    await machine_row(mid)
    return await agent_call(mid, 'files', path)


def export_name(name):
    safe = re.sub(r'[^A-Za-z0-9_.-]', '_', name or 'file') or 'file'
    target = config.EXPORTS / safe
    stem, suffix = target.stem, target.suffix
    n = 1
    while target.exists():
        target = config.EXPORTS / f'{stem}-{n}{suffix}'
        n += 1
    return target


@app.get('/api/machines/{mid}/file')
async def machine_file_get(mid: str, path: str, raw: bool = False, export: bool = False, download: bool = False):
    await machine_row(mid)
    client = await machines.client_for(mid)
    try:
        if raw or export or download:
            data = await client.download_file(path)
            if export or download:
                config.EXPORTS.mkdir(parents=True, exist_ok=True)
                target = export_name(Path(path).name)
                target.write_bytes(data)
                media = mimetypes.guess_type(target.name)[0] or 'application/octet-stream'
                return FileResponse(target, filename=target.name, media_type=media)
            media = mimetypes.guess_type(Path(path).name)[0] or 'application/octet-stream'
            return Response(content=data, media_type=media, headers={'Cache-Control': 'no-store'})
        return await client.read_file(path)
    except Exception as exc:
        fail(exc)


@app.put('/api/machines/{mid}/file')
async def machine_file_put(mid: str, path: str, request: Request):
    await machine_row(mid)
    raw = await request.body()
    try:
        if 'application/json' in request.headers.get('content-type', ''):
            data = json.loads(raw or b'{}')
            content = data.get('content', '')
            return await agent_call(mid, 'write_file', path, str(content), 'json')
        return await agent_call(mid, 'write_file', path, raw)
    except HTTPException:
        raise
    except Exception as exc:
        fail(exc)


@app.post('/api/machines/{mid}/upload')
async def machine_upload(mid: str, request: Request, path: str = '.'):
    await machine_row(mid)
    ctype = request.headers.get('content-type', '')
    try:
        if 'multipart/form-data' in ctype:
            form = await request.form()
            upload = form.get('file')
            if upload is None or not hasattr(upload, 'read'):
                raise HTTPException(400, 'Choose a file to upload.')
            data = await upload.read()
            filename = getattr(upload, 'filename', None) or 'upload.bin'
        else:
            data = await request.body()
            filename = request.headers.get('X-Filename') or request.query_params.get('name') or 'upload.bin'
        client = await machines.client_for(mid)
        return await client.upload(path, filename, data)
    except Exception as exc:
        fail(exc)


@app.post('/api/machines/{mid}/mkdir')
async def machine_mkdir(mid: str, body: dict):
    await machine_row(mid)
    return await agent_call(mid, 'mkdir', body.get('path'))


@app.post('/api/machines/{mid}/rename')
async def machine_rename(mid: str, body: dict):
    await machine_row(mid)
    src = body.get('from', body.get('from_path', body.get('old')))
    dst = body.get('to', body.get('to_path', body.get('new')))
    return await agent_call(mid, 'rename', src, dst)


@app.delete('/api/machines/{mid}/file')
async def machine_file_delete(mid: str, path: str):
    await machine_row(mid)
    return await agent_call(mid, 'delete', path)


@app.post('/api/machines/{mid}/file/save-to-library')
async def machine_file_save_library(mid: str, body: dict):
    machine = await machine_row(mid)
    path = body.get('path')
    if not path:
        raise HTTPException(400, 'No file chosen.')
    client = await machines.client_for(mid)
    try:
        data = await client.download_file(path)
        base = Path(path).name or 'file.bin'
        name = str(body.get('name') or base).strip()
        item = await library.add_bytes(data, base, name, f"Saved from {machine['name']}")
        await events.log(mid, 'data', f'Saved {base} to the Data library')
        return item
    except Exception as exc:
        fail(exc)


# ---------------------------------------------------------------- desktop
@app.get('/api/machines/{mid}/desktop')
async def machine_desktop(mid: str):
    await machine_row(mid)
    try:
        return await machines.get_desktop_info(mid)
    except Exception as exc:
        fail(exc)


@app.post('/api/machines/{mid}/desktop/install')
async def machine_desktop_install(mid: str):
    machine = await machine_row(mid)
    if machine['provider'] == 'demo':
        raise HTTPException(400, 'The demo machine runs on your Mac and has no desktop. Add a Linux machine to use this.')
    try:
        result = await machines.run_job(mid, 'desktop_install')
        await events.log(mid, 'desktop', 'Installing the desktop…')
        return {'job_id': result['job_id']}
    except Exception as exc:
        fail(exc)


@app.post('/api/machines/{mid}/desktop/start')
async def machine_desktop_start(mid: str, body: dict = None):
    await machine_row(mid)
    body = body or {}
    try:
        return await machines.start_desktop(mid, body.get('geometry', '1600x900'))
    except Exception as exc:
        fail(exc, 400 if 'demo machine' in str(exc).lower() else 502)


@app.post('/api/machines/{mid}/desktop/stop')
async def machine_desktop_stop(mid: str):
    await machine_row(mid)
    try:
        return await machines.stop_desktop(mid)
    except Exception as exc:
        fail(exc)


@app.get('/api/machines/{mid}/desktop/clipboard')
async def machine_clipboard_get(mid: str):
    await machine_row(mid)
    return await agent_call(mid, 'desktop_clipboard_get')


@app.post('/api/machines/{mid}/desktop/clipboard')
async def machine_clipboard_set(mid: str, body: dict):
    await machine_row(mid)
    return await agent_call(mid, 'desktop_clipboard_set', str(body.get('text', '')))


@app.post('/api/machines/{mid}/desktop/launch')
async def machine_desktop_launch(mid: str, body: dict):
    await machine_row(mid)
    return await agent_call(mid, 'desktop_launch', str(body.get('cmd', '')))


@app.post('/api/machines/{mid}/desktop/shortcut')
async def machine_desktop_shortcut(mid: str, body: dict):
    await machine_row(mid)
    return await agent_call(mid, 'desktop_shortcut', body.get('name'), body.get('exec'), body.get('icon'))


# ---------------------------------------------------------------- apps
@app.get('/api/machines/{mid}/apps')
async def machine_apps(mid: str):
    await machine_row(mid)
    return await agent_call(mid, 'apps')


@app.post('/api/machines/{mid}/apps/{app_id}/install')
async def machine_app_install(mid: str, app_id: str):
    await machine_row(mid)
    allowed = {'desktop', 'ollama', 'lmstudio', 'blender', 'comfyui'}
    if app_id not in allowed:
        raise HTTPException(404, 'Unknown app.')
    result = await agent_call(mid, 'app_install', app_id)
    return {'job_id': result['job_id']} if isinstance(result, dict) and 'job_id' in result else result


# ---------------------------------------------------------------- scripts library
@app.get('/api/scripts')
async def scripts_list():
    return await db.all('SELECT * FROM scripts ORDER BY name')


def script_filename(value):
    name = str(value or '').strip()
    if not name:
        raise HTTPException(400, 'Enter a script name.')
    if not name.endswith('.py'):
        name += '.py'
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', name) or name in ('.py', '..py') or len(name) > 100:
        raise HTTPException(400, 'Use letters, digits, dots, dashes or underscores for the name.')
    return name


@app.post('/api/scripts')
async def scripts_save(body: dict):
    name = script_filename(body.get('name'))
    code = str(body.get('code') or '')
    now = time.time()
    sid = body.get('id')
    if sid:
        row = await db.one('SELECT * FROM scripts WHERE id=?', sid)
        if not row:
            raise HTTPException(404, 'Script not found.')
        dup = await db.one('SELECT id FROM scripts WHERE name=? AND id!=?', name, sid)
        if dup:
            raise HTTPException(409, 'A script with that name already exists.')
        await db.execute('UPDATE scripts SET name=?, code=?, updated_at=? WHERE id=?', name, code, now, sid)
        return await db.one('SELECT * FROM scripts WHERE id=?', sid)
    if await db.one('SELECT id FROM scripts WHERE name=?', name):
        raise HTTPException(409, 'A script with that name already exists.')
    sid = uuid.uuid4().hex
    await db.execute('INSERT INTO scripts(id,name,code,created_at,updated_at) VALUES(?,?,?,?,?)', sid, name, code, now, now)
    return await db.one('SELECT * FROM scripts WHERE id=?', sid)


@app.delete('/api/scripts/{sid}')
async def scripts_delete(sid: str):
    await db.execute('DELETE FROM scripts WHERE id=?', sid)
    return {'ok': True}


@app.post('/api/scripts/{sid}/run')
async def scripts_run(sid: str, body: dict):
    row = await db.one('SELECT * FROM scripts WHERE id=?', sid)
    if not row:
        raise HTTPException(404, 'Script not found.')
    machine = await machine_row(body.get('machine_id', ''))
    client = await machines.client_for(machine['id'])
    try:
        await client.script_save(row['name'], row['code'])
        result = await client.script_run(row['name'], str(body.get('args') or ''))
        return {'job_id': result['job_id']}
    except HTTPException:
        raise
    except Exception as exc:
        fail(exc)


# ---------------------------------------------------------------- snapshots
async def snapshot_row(sid):
    row = await db.one('SELECT * FROM snapshots WHERE id=?', sid)
    if not row:
        raise HTTPException(404, 'Snapshot not found.')
    return row


def safe_snapshot_path(row):
    path = Path(row['path']).resolve()
    if not path.is_relative_to(config.SNAPSHOTS.resolve()) or path.suffix not in ('.tgz', '.gz', '.tar'):
        raise HTTPException(400, 'Snapshot path is outside Orbit storage.')
    return path


@app.get('/api/machines/{mid}/snapshots')
async def machine_snapshots(mid: str):
    await machine_row(mid)
    return await db.all('SELECT * FROM snapshots WHERE machine_id=? ORDER BY created_at DESC', mid)


@app.get('/api/snapshots')
async def all_snapshots(machine_id: str = None):
    if machine_id:
        return await db.all('SELECT * FROM snapshots WHERE machine_id=? ORDER BY created_at DESC', machine_id)
    return await db.all('SELECT * FROM snapshots ORDER BY created_at DESC')


@app.post('/api/machines/{mid}/snapshot')
async def machine_snapshot(mid: str, body: dict = None):
    machine = await machine_row(mid)
    body = body or {}
    prefix = await setting('snapshot_prefix', 'orbit-snapshot')
    default_name = f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}"
    name = str(body.get('name') or default_name).strip()[:100] or default_name
    client = await machines.client_for(mid)
    try:
        await client.snapshot_make(name)
        data = await client.snapshot_download(name)
        config.SNAPSHOTS.mkdir(parents=True, exist_ok=True)
        sid = uuid.uuid4().hex
        path = (config.SNAPSHOTS / f'{sid}.tgz').resolve()
        if not path.is_relative_to(config.SNAPSHOTS.resolve()):
            raise RuntimeError('Invalid snapshot path.')
        tmp = path.with_suffix('.tmp')
        tmp.write_bytes(data)
        os.replace(tmp, path)
        now = time.time()
        await db.execute('INSERT INTO snapshots(id,machine_id,name,path,size_bytes,created_at) VALUES(?,?,?,?,?,?)',
                         sid, mid, name, str(path), len(data), now)
        await events.log(mid, 'snapshot', f'Saved snapshot "{name}" ({len(data)} bytes)')
        return await snapshot_row(sid)
    except Exception as exc:
        fail(exc)


@app.post('/api/machines/{mid}/snapshot/{sid}/restore')
async def machine_snapshot_restore(mid: str, sid: str):
    await machine_row(mid)
    row = await snapshot_row(sid)
    if row['machine_id'] != mid:
        raise HTTPException(404, 'Snapshot not found for this machine.')
    path = safe_snapshot_path(row)
    if not path.is_file():
        raise HTTPException(404, 'Snapshot file is missing.')
    try:
        await machines.client_for(mid)
        await (await machines.client_for(mid)).snapshot_restore(path.read_bytes())
        await events.log(mid, 'snapshot', f'Restored snapshot "{row["name"]}"')
        return {'ok': True}
    except Exception as exc:
        fail(exc)


@app.get('/api/snapshots/{sid}/download')
async def snapshot_download(sid: str):
    row = await snapshot_row(sid)
    path = safe_snapshot_path(row)
    if not path.is_file():
        raise HTTPException(404, 'Snapshot file is missing.')
    return FileResponse(path, filename=re.sub(r'[^A-Za-z0-9_.-]', '_', row['name']) + '.tgz')


@app.delete('/api/snapshots/{sid}')
async def snapshot_delete(sid: str):
    row = await snapshot_row(sid)
    path = safe_snapshot_path(row)
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    await db.execute('DELETE FROM snapshots WHERE id=?', sid)
    return {'ok': True}


# ---------------------------------------------------------------- events and links
@app.get('/api/events')
async def events_list(machine_id: str = None, limit: int = 200):
    limit = max(1, min(2000, int(limit or 200)))
    return await events.listing(machine_id or None, limit)


@app.websocket('/ws/events')
async def events_socket(ws: WebSocket):
    if not _trusted_ws(ws):
        await ws.close(code=1008)
        return
    await ws.accept()
    queue = events.subscribe()
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=20)
                await ws.send_json(event)
            except asyncio.TimeoutError:
                await ws.send_json({'kind': 'ping', 'ts': time.time(), 'text': '', 'machine_id': None})
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        events.unsubscribe(queue)


@app.post('/api/open-external')
async def open_external(body: dict):
    try:
        browser.open_external(body.get('url'))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except Exception:
        raise HTTPException(500, 'Could not open the default browser.') from None
    return {'ok': True}


# ---------------------------------------------------------------- terminal proxy
@app.websocket('/ws/term/{mid}')
async def terminal_socket(ws: WebSocket, mid: str):
    import websockets
    if not _trusted_ws(ws):
        await ws.close(code=1008)
        return
    await ws.accept()
    try:
        client = await machines.client_for(mid)
    except Exception as exc:
        with contextlib.suppress(Exception):
            await ws.send_json({'type': 'out', 'data': '\r\n' + secrets_store.mask_known(str(exc)) + '\r\n'})
            await ws.send_json({'type': 'exit', 'code': 1})
        with contextlib.suppress(Exception):
            await ws.close(code=1011)
        return
    try:
        async with websockets.connect(client.ws_url, additional_headers={'X-Orbit-Token': client.token}, max_size=None, open_timeout=10) as upstream:
            async def browser_to_agent():
                while True:
                    message = await ws.receive_text()
                    await upstream.send(message)

            async def agent_to_browser():
                async for message in upstream:
                    if isinstance(message, bytes):
                        message = message.decode(errors='replace')
                    await ws.send_text(message)

            tasks = [asyncio.create_task(browser_to_agent()), asyncio.create_task(agent_to_browser())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                with contextlib.suppress(asyncio.CancelledError):
                    exc = task.exception()
                    if exc and not isinstance(exc, WebSocketDisconnect):
                        raise exc
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    except Exception:
        with contextlib.suppress(Exception):
            await ws.send_json({'type': 'out', 'data': '\r\nConnection to the agent was lost. Reconnecting is safe; open the terminal again if this stays stuck.\r\n'})
    finally:
        with contextlib.suppress(Exception):
            await ws.close()


def run():
    config.HOST = '127.0.0.1'
    uvicorn.run(app, host='127.0.0.1', port=config.PORT, log_level='warning', access_log=False)
