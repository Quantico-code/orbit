"""Machine lifecycle, ready step, warnings and runtime providers."""
import asyncio
import contextlib
import json
import time
import uuid
from urllib.parse import quote
import shutil
from pathlib import Path

from . import accounts, config, cost, db, events, library, secrets_store
from .providers import DemoProvider, SSHProvider, RunPodProvider

_providers = {}
_boot_tasks = {}
_vnc = {}
_cost_task = None


def parse(row):
    if not row:
        return None
    row = dict(row)
    try:
        row['meta'] = json.loads(row.get('meta') or '{}')
    except Exception:
        row['meta'] = {}
    if row.get('status') == 'busy':
        row['status'] = 'ready'
    return row


async def get_machine(mid, fresh=False):
    if not fresh and mid in _providers:
        return _providers[mid].machine
    return parse(await db.one('SELECT * FROM machines WHERE id=?', mid))


def public(machine):
    if not machine:
        return None
    row = dict(machine)
    meta = dict(row.get('meta') or {})
    for sensitive in ('password_enc', 'password', 'token', 'vnc_password'):
        meta.pop(sensitive, None)
    row['meta'] = meta
    row['cost'] = cost.describe(row)
    row['can_run_desktop'] = row.get('provider') != 'demo'
    row['warnings'] = list(meta.get('warnings') or [])
    return row


def desktop_view_url(port, password):
    return f'http://127.0.0.1:{int(port)}/vnc.html?autoconnect=true&resize=scale&password={quote(str(password), safe="")}'


async def save(machine):
    await db.execute('''UPDATE machines SET status=?, status_text=?, gpu_name=?, gpu_total_mb=?, work_dir=?,
        provider_ref=?, meta=?, last_seen_at=? WHERE id=?''',
        machine.get('status'), machine.get('status_text'), machine.get('gpu_name'), machine.get('gpu_total_mb'),
        machine.get('work_dir'), machine.get('provider_ref'), json.dumps(machine.get('meta') or {}),
        time.time(), machine['id'])


def make_notify(machine):
    mid = machine['id']

    async def notify(status, text=None):
        if machine.get('provider') == 'runpod':
            cost.update(machine)
        if status is not None:
            machine['status'] = status
            if text is not None:
                machine['status_text'] = text
            elif status in ('ready', 'stopped'):
                machine['status_text'] = None
        elif text is not None:
            machine['status_text'] = text
        if machine.get('provider') == 'runpod':
            cost.update(machine)
        await save(machine)
        if text is not None:
            kind = 'status' if status not in ('error', 'lost') else status
            await events.emit(kind, text, mid, status=status)
        elif status in ('ready', 'stopped'):
            await events.emit('state', status, mid, persist=False, status=status)
        if status == 'stopped':
            _vnc.pop(mid, None)
    return notify


async def create_provider(machine):
    mid = machine['id']
    notify = make_notify(machine)
    if machine['provider'] == 'demo':
        provider = DemoProvider(machine, notify)
    elif machine['provider'] == 'ssh':
        provider = SSHProvider(machine, notify)
    elif machine['provider'] == 'runpod':
        key = await accounts.runpod_key()
        if not key:
            raise RuntimeError('Connect RunPod in Settings → Accounts first.')
        if not machine['meta'].get('key_file'):
            machine['meta']['key_file'] = str(config.SSH / 'orbit_ed25519')
        provider = RunPodProvider(machine, notify, key, config.public_key())
    else:
        raise RuntimeError('Unknown machine provider.')
    _providers[mid] = provider
    return provider


async def client_for(mid):
    provider = _providers.get(mid)
    if not provider or not provider.client:
        raise RuntimeError('This machine is not connected. Start it first.')
    return provider.client


def add_warning(machine, kind, text):
    meta = machine.setdefault('meta', {})
    warnings = [w for w in meta.get('warnings', []) if w.get('kind') != kind]
    warnings.append({'kind': kind, 'text': secrets_store.mask_known(text)})
    meta['warnings'] = warnings


def clear_warning(machine, kind):
    meta = machine.setdefault('meta', {})
    warnings = [w for w in meta.get('warnings', []) if w.get('kind') != kind]
    if warnings:
        meta['warnings'] = warnings
    else:
        meta.pop('warnings', None)


async def _push_secrets(machine, client, env=None):
    top = machine
    env = await secrets_store.for_machine(top) if env is None else env
    try:
        # Always send the complete file, even when empty, so removed secrets disappear.
        await client.push_secrets(env)
        await events.log(top['id'], 'secrets', f'{len(env)} secrets sent' if env else 'No secrets to send')
        return True, None
    except Exception as exc:
        message = secrets_store.mask_secret_text(str(exc) or 'Could not send secrets.', list(env.values()))
        return False, secrets_store.mask_known(message)


async def ready_step(mid, client=None):
    machine = await get_machine(mid, fresh=(mid not in _providers))
    if not machine:
        raise RuntimeError('Machine not found.')
    client = client or await client_for(mid)
    ok, error = await _push_secrets(machine, client)
    if not ok:
        add_warning(machine, 'secrets', f'Secrets were not sent: {error}')
        await events.log(mid, 'warning', f'Secrets were not sent: {error}')
    else:
        clear_warning(machine, 'secrets')

    async def progress(text):
        machine['status_text'] = text
        await save(machine)
        await events.emit('input_progress', text, mid, persist=False)

    try:
        await library.sync_inputs(machine, client, progress)
        clear_warning(machine, 'data')
        await events.log(mid, 'data', 'Data synced')
    except Exception as exc:
        message = secrets_store.mask_known(str(exc) or 'Could not copy data.')
        add_warning(machine, 'data', f'Data was not fully copied: {message}')
        await events.log(mid, 'warning', f'Data was not fully copied: {message}')
    machine['status_text'] = None
    machine['status'] = 'ready'
    await save(machine)
    await events.emit('ready', 'Machine ready', mid)
    return machine


async def _boot(mid, resume=False):
    provider = None
    try:
        machine = await get_machine(mid, fresh=True)
        if not machine:
            return
        provider = _providers.get(mid) or await create_provider(machine)
        client = await provider.start(resume=resume)
        provider.client = client
        _providers[mid] = provider
        try:
            info = await client.sys()
            machine['work_dir'] = info.get('work_dir') or machine.get('work_dir')
            gpus = info.get('gpu') or []
            if gpus:
                machine['gpu_name'] = gpus[0].get('name')
                machine['gpu_total_mb'] = gpus[0].get('mem_total_mb')
            await save(machine)
        except Exception:
            pass
        await ready_step(mid, client)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        message = secrets_store.mask_known(str(exc) or 'Could not start this machine.')
        machine = _providers[mid].machine if mid in _providers else await get_machine(mid, fresh=True)
        if machine and machine.get('status') != 'error':
            notify = make_notify(machine)
            await notify('error', message)
        elif machine:
            machine['status'] = 'error'
            machine['status_text'] = message
            await save(machine)
        await events.log(mid, 'error', message)
    finally:
        _boot_tasks.pop(mid, None)


async def launch(mid, resume=False):
    old = _boot_tasks.get(mid)
    if old and not old.done():
        return old
    task = asyncio.create_task(_boot(mid, resume=resume))
    _boot_tasks[mid] = task
    return task


async def start_machine(mid):
    machine = await get_machine(mid)
    if not machine:
        raise RuntimeError('Machine not found.')
    if machine.get('provider') == 'runpod' and not await accounts.runpod_key():
        raise RuntimeError('Connect RunPod in Settings → Accounts first.')
    if machine['status'] in ('ready', 'starting', 'booting') or mid in _boot_tasks:
        return public(machine)
    # Drop any stale, disconnected provider.
    old = _providers.pop(mid, None)
    if old and old.client:
        with contextlib.suppress(Exception):
            await old.disconnect() if hasattr(old, 'disconnect') else await old.stop()
    await launch(mid, resume=True)
    return public(machine)


async def stop_machine(mid):
    machine = await get_machine(mid)
    if not machine:
        raise RuntimeError('Machine not found.')
    if machine.get('provider') == 'runpod':
        cost.update(machine)
        await save(machine)
    task = _boot_tasks.pop(mid, None)
    if task and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
    provider = _providers.get(mid)
    if machine.get('provider') == 'runpod':
        if not provider and machine.get('provider_ref'):
            provider = await create_provider(machine)
        if provider:
            await provider.stop()
        else:
            await make_notify(machine)('stopped', None)
    elif provider:
        await provider.stop()
    else:
        await make_notify(machine)('stopped', None)
    _providers.pop(mid, None)
    _vnc.pop(mid, None)
    return public(await get_machine(mid))


async def restart_machine(mid):
    machine = await get_machine(mid)
    if not machine:
        raise RuntimeError('Machine not found.')
    if machine['status'] in ('ready', 'busy', 'lost', 'booting', 'error', 'starting') or mid in _providers:
        with contextlib.suppress(Exception):
            await stop_machine(mid)
    return await start_machine(mid)


async def delete_machine(mid):
    machine = await get_machine(mid)
    if not machine:
        return
    task = _boot_tasks.pop(mid, None)
    if task and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
    provider = _providers.get(mid)
    if machine['provider'] == 'runpod':
        if machine.get('provider_ref'):
            if not provider:
                provider = await create_provider(machine)
            await provider.delete()
        else:
            if provider:
                with contextlib.suppress(Exception):
                    await provider.disconnect()
    elif provider:
        await provider.delete()
    _providers.pop(mid, None)
    _vnc.pop(mid, None)
    await db.execute('DELETE FROM machine_data WHERE machine_id=?', mid)
    await db.execute('DELETE FROM snapshots WHERE machine_id=?', mid)
    await db.execute('DELETE FROM machines WHERE id=?', mid)


async def push_secrets(mid):
    machine = await get_machine(mid)
    client = await client_for(mid)
    env = await secrets_store.for_machine(machine)
    ok, error = await _push_secrets(machine, client, env)
    if ok:
        clear_warning(machine, 'secrets')
        await save(machine)
        return {'ok': True, 'count': len(env)}
    add_warning(machine, 'secrets', f'Secrets were not sent: {error}')
    await save(machine)
    await events.log(mid, 'warning', f'Secrets were not sent: {error}')
    raise RuntimeError(f'Secrets were not sent: {error}')


async def push_data(mid):
    machine = await get_machine(mid)
    client = await client_for(mid)

    async def progress(text):
        machine['status_text'] = text
        await save(machine)
        await events.emit('input_progress', text, mid, persist=False)

    try:
        result = await library.sync_inputs(machine, client, progress)
        clear_warning(machine, 'data')
        machine['status_text'] = None
        await save(machine)
        await events.log(mid, 'data', f"Data synced ({result.get('queued', 0)} new files)" if isinstance(result, dict) else 'Data synced')
        return {'ok': True, **(result if isinstance(result, dict) else {})}
    except Exception as exc:
        message = secrets_store.mask_known(str(exc) or 'Could not copy data.')
        add_warning(machine, 'data', f'Data was not fully copied: {message}')
        machine['status_text'] = None
        await save(machine)
        await events.log(mid, 'warning', f'Data was not fully copied: {message}')
        raise RuntimeError(f'Data was not fully copied: {message}')


async def get_desktop_info(mid):
    machine = await get_machine(mid)
    if machine['provider'] == 'demo':
        return {'installed': False, 'running': False, 'geometry': '1600x900', 'view_url': None, 'demo': True}
    client = await client_for(mid)
    info = await client.desktop()
    info['demo'] = False
    password = _vnc.get(mid)
    if info.get('running') and not password:
        try:
            started = await client.desktop_start(info.get('geometry') or '1600x900', reuse=True)
            password = started.get('password')
            if password:
                _vnc[mid] = password
        except Exception:
            pass
    provider = _providers.get(mid)
    port = provider.meta.get('local_desktop_port') if provider else None
    if info.get('running') and port and password:
        info['view_url'] = desktop_view_url(port, password)
    else:
        info['view_url'] = None
        if info.get('running'):
            info['running'] = False
    return info


async def start_desktop(mid, geometry):
    machine = await get_machine(mid)
    if machine['provider'] == 'demo':
        raise RuntimeError('The demo machine has no desktop. Add a Linux machine to use this.')
    if geometry not in ('1280x720', '1600x900', '1920x1080'):
        raise RuntimeError('Unsupported desktop resolution.')
    client = await client_for(mid)
    # A start request always applies the requested geometry; the agent stops an existing session first.
    result = await client.desktop_start(geometry)
    if result.get('password'):
        _vnc[mid] = result['password']
    return await get_desktop_info(mid)


async def stop_desktop(mid):
    machine = await get_machine(mid)
    if machine['provider'] == 'demo':
        return {'ok': True, 'running': False}
    client = await client_for(mid)
    await client.desktop_stop()
    _vnc.pop(mid, None)
    return {'ok': True, 'running': False}


async def run_job(mid, method, *args, **kwargs):
    """Call an agent job starter and return {'job_id': id}."""
    client = await client_for(mid)
    result = await getattr(client, method)(*args, **kwargs)
    if isinstance(result, dict) and 'job_id' in result:
        return result
    raise RuntimeError('The agent did not start a job.')


async def sync_stale():
    """After an app restart no SSH forwards exist. Keep rows, but ask the user to reconnect."""
    for row in await db.all('SELECT * FROM machines'):
        machine = parse(row)
        if machine['status'] == 'stopped':
            continue
        if machine['provider'] == 'runpod':
            cost.update(machine)
            machine['status'] = 'lost'
            machine['status_text'] = 'Orbit restarted. The pod may still be running. Start to reconnect, then Stop when done.'
            machine['meta'].pop('local_api_port', None)
            machine['meta'].pop('local_desktop_port', None)
        else:
            machine['status'] = 'stopped'
            machine['status_text'] = None
            machine['meta'].pop('local_api_port', None)
            machine['meta'].pop('local_desktop_port', None)
        await save(machine)


async def tick_costs():
    for row in await db.all("SELECT * FROM machines WHERE provider='runpod'"):
        machine = parse(row)
        if machine['status'] != 'stopped' or machine['meta'].get('cost_since') is not None:
            cost.update(machine)
            await save(machine)
            await events.emit('cost', '', machine['id'], persist=False, cost=cost.describe(machine))


async def cost_loop():
    while True:
        await asyncio.sleep(30)
        try:
            await tick_costs()
        except Exception:
            pass


def start_cost_loop():
    global _cost_task
    if _cost_task is None or _cost_task.done():
        _cost_task = asyncio.create_task(cost_loop())


async def stop_all():
    """Stop local providers and close forwards on app shutdown. RunPod pods are not deleted."""
    for mid, task in list(_boot_tasks.items()):
        if task and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
    for mid, provider in list(_providers.items()):
        machine = provider.machine
        if machine.get('provider') == 'runpod':
            cost.update(machine)
            with contextlib.suppress(Exception):
                await save(machine)
            # Disconnect SSH but leave the pod as it is. The user decides when to Stop.
            with contextlib.suppress(Exception):
                await provider.disconnect()
        else:
            with contextlib.suppress(Exception):
                await provider.stop()
    _providers.clear()


def stats():
    return {'providers': list(_providers), 'boot_tasks': [k for k, v in _boot_tasks.items() if not v.done()]}
