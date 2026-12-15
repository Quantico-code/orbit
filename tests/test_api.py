"""FastAPI end-to-end tests with fake providers and fake RemoteClients. No network."""
import asyncio
import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from starlette.testclient import TestClient

from orbit import accounts, browser, config, db, events, library, machines, secrets_store
from orbit import main
from orbit.providers import runpod


class FakeClient:
    def __init__(self, log=None, fail_secrets=False, fail_data=False):
        self.log = log if log is not None else []
        self.remote_inputs = {}
        self.fail_secrets = fail_secrets
        self.fail_data = fail_data

    async def push_secrets(self, env):
        self.log.append('secrets')
        if self.fail_secrets:
            raise RuntimeError('could not send ' + ' '.join(env.values()))
        return {'count': len(env)}

    async def inputs_manifest(self):
        self.log.append('manifest')
        if self.fail_data:
            raise RuntimeError('disk full')
        return {'items': {k: dict(v) for k, v in self.remote_inputs.items()}}

    async def inputs_folder(self, dest):
        self.log.append('folder')
        self.remote_inputs.setdefault(dest, {})

    async def inputs_upload_file(self, dest, rel, path):
        self.log.append(('upload', dest, rel))
        data = Path(path).read_bytes()
        self.remote_inputs.setdefault(dest, {})[rel] = hashlib.sha256(data).hexdigest()
        return {'ok': True, 'sha256': self.remote_inputs[dest][rel]}

    async def inputs_cleanup(self, keep):
        self.log.append('cleanup')
        for dest in list(self.remote_inputs):
            allowed = set(keep.get(dest, []))
            self.remote_inputs[dest] = {k: v for k, v in self.remote_inputs[dest].items() if k in allowed}
            if dest not in keep:
                self.remote_inputs.pop(dest)

    async def sys(self):
        return {'work_dir': '/home/u/orbit/work', 'gpu': [], 'hostname': 'fake'}

    async def exec(self, cmd, cwd=None, timeout_s=120, use_secrets=True):
        self.log.append(('exec', cmd))
        return {'stdout': 'ok', 'stderr': '', 'exit_code': 0, 'duration_s': 0.01}

    async def script_save(self, name, code):
        self.log.append(('script_save', name, code))
        return {'ok': True}

    async def script_run(self, name, args=''):
        self.log.append(('script_run', name, args))
        return {'job_id': 'job-1'}

    async def snapshot_make(self, name):
        self.log.append(('snapshot_make', name))
        return {'ok': True}

    async def snapshot_download(self, name):
        self.log.append(('snapshot_download', name))
        return b'fake-tar-bytes'

    async def snapshot_restore(self, content):
        self.log.append(('snapshot_restore', content))
        return {'ok': True}


class FakeProvider:
    can_run_desktop = True

    def __init__(self, machine, notify, client=None, fail_start=None):
        self.machine, self.notify = machine, notify
        self.client = client or FakeClient()
        self.fail_start = fail_start
        self.disconnected = False

    async def start(self, resume=False):
        if self.fail_start:
            raise RuntimeError(self.fail_start)
        await self.notify('booting', 'Fake booting…')
        return self.client

    async def stop(self):
        await self.notify('stopped', None)

    async def delete(self):
        await self.stop()

    async def disconnect(self):
        self.disconnected = True


@pytest.fixture(autouse=True)
def clear_runtime():
    machines._providers.clear()
    machines._boot_tasks.clear()
    machines._vnc.clear()
    yield
    for task in list(machines._boot_tasks.values()):
        if task and not task.done():
            task.cancel()
    machines._providers.clear()
    machines._boot_tasks.clear()
    machines._vnc.clear()


async def insert_machine(mid, provider='ssh', status='stopped', meta=None, name='Box'):
    await db.execute('INSERT INTO machines(id,name,provider,grp,status,meta,created_at,work_dir) VALUES(?,?,?,?,?,?,?,?)',
                     mid, name, provider, 'Default', status, json.dumps(meta or {}), time.time(), '/home/u/orbit/work')


def test_ready_step_order_warnings_and_masking(db_ready, tmp_path, monkeypatch):
    async def go():
        src = tmp_path / 'input.txt'
        src.write_text('hello data')
        item = await library.add(src, 'Input')
        await secrets_store.save('API_TOKEN', 'super-secret-value-123', {'all': True})
        await secrets_store.save('OTHER_MACHINE', 'only-b-value-999', {'machine_ids': ['b']})
        # Successful path: secrets -> data (manifest, folder, upload, cleanup) -> ready.
        await insert_machine('a')
        await db.execute('INSERT INTO machine_data(machine_id,data_id,dest) VALUES(?,?,?)', 'a', item['id'], 'Input')
        client = FakeClient()
        event_log = []
        original_emit = events.emit
        ready_status = []
        async def spy(kind, text='', machine_id=None, persist=True, **extra):
            if kind != 'input_progress':
                event_log.append((kind, text))
            if kind == 'ready':
                row = await db.one('SELECT status FROM machines WHERE id=?', machine_id)
                ready_status.append(row['status'])
            return await original_emit(kind, text, machine_id, persist=persist, **extra)
        monkeypatch.setattr(events, 'emit', spy)
        result = await machines.ready_step('a', client)
        assert result['status'] == 'ready'
        assert client.log == ['secrets', 'manifest', 'folder', ('upload', 'Input', 'input.txt'), 'cleanup']
        assert event_log[-1] == ('ready', 'Machine ready') and ready_status == ['ready']
        joined = json.dumps(event_log)
        assert 'super-secret-value-123' not in joined and 'only-b-value-999' not in joined
        rows = await db.all('SELECT text FROM events')
        all_text = json.dumps(rows)
        assert 'super-secret-value-123' not in all_text and 'only-b-value-999' not in all_text
        assert result['meta'].get('warnings') is None
        # Failure in secrets and data keeps the machine ready with masked warnings.
        await insert_machine('b')
        bad = FakeClient(fail_secrets=True)
        result = await machines.ready_step('b', bad)
        assert result['status'] == 'ready'
        texts = json.dumps(result['meta']['warnings'], ensure_ascii=False)
        assert 'secrets' in texts and 'super-secret-value-123' not in texts and '••••' in texts
        assert bad.log == ['secrets', 'manifest', 'cleanup']  # data still ran after secret failure
        await insert_machine('c')
        bad_data = FakeClient(fail_data=True)
        result = await machines.ready_step('c', bad_data)
        assert result['status'] == 'ready'
        warn = result['meta']['warnings']
        assert any(w['kind'] == 'data' and 'Data was not fully copied' in w['text'] for w in warn)
        row = await db.one('SELECT status, status_text, meta FROM machines WHERE id=?', 'c')
        assert row['status'] == 'ready' and row['status_text'] is None
        assert 'super-secret-value-123' not in row['meta']
    asyncio.run(go())


def test_status_transitions_start_ready_stop(db_ready, monkeypatch):
    async def go():
        client = FakeClient()
        monkeypatch.setattr(machines, 'DemoProvider', lambda machine, notify: FakeProvider(machine, notify, client))
        await insert_machine('d1', provider='demo', status='stopped')
        public = await machines.start_machine('d1')
        for _ in range(200):
            if 'd1' not in machines._boot_tasks:
                break
            await asyncio.sleep(0.01)
        row = await machines.get_machine('d1', fresh=True)
        assert row['status'] == 'ready' and row['status_text'] is None
        assert machines.public(row)['can_run_desktop'] is False
        kinds = [e['kind'] for e in await events.listing('d1')]
        assert 'status' in kinds and 'ready' in kinds
        assert any('Fake booting' in e['text'] for e in await events.listing('d1'))
        stopped = await machines.stop_machine('d1')
        assert stopped['status'] == 'stopped'
        assert 'd1' not in machines._providers
        # Failing start records an error and clears the boot flag.
        monkeypatch.setattr(machines, 'DemoProvider', lambda machine, notify: FakeProvider(machine, notify, client, fail_start='no room'))
        await insert_machine('d2', provider='demo', status='stopped')
        await machines.start_machine('d2')
        for _ in range(200):
            if 'd2' not in machines._boot_tasks:
                break
            await asyncio.sleep(0.01)
        row = await machines.get_machine('d2', fresh=True)
        assert row['status'] == 'error' and 'no room' in row['status_text']
    asyncio.run(go())


def test_machine_crud_per_provider_and_price_ack(db_ready, monkeypatch):
    async def setup():
        src = config.ROOT / 'seed.txt'
        src.write_text('seed')
        item = await library.add(src, 'Seed')
        await db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('runpod_key_enc',?)", secrets_store.encrypt_text('rp_test_key_12345'))
        return item
    item = asyncio.run(setup())
    launched = []
    async def fake_launch(mid, resume=False):
        launched.append((mid, resume))
    monkeypatch.setattr(machines, 'launch', fake_launch)
    created_pods = []
    async def fake_create_pod(api_key, name, gpu_id, disk_gb, public_key):
        created_pods.append({'api_key': api_key, 'name': name, 'gpu_id': gpu_id, 'disk_gb': disk_gb, 'public_key': public_key})
        return {'id': 'podxyz', 'status': 'RUNNING'}
    monkeypatch.setattr(runpod, 'create_pod', fake_create_pod)
    async def fake_list_gpus(api_key=None):
        return {'gpus': [{'id': 'NVIDIA A40', 'name': 'A40', 'price': 0.20, 'live': True}], 'any_price': 0.20, 'live': True, 'error': None}
    monkeypatch.setattr(runpod, 'list_gpus', fake_list_gpus)
    with TestClient(main.app, base_url='http://127.0.0.1:8766') as client:
        # Demo with initial data
        r = client.post('/api/machines', json={'provider': 'demo', 'name': 'Demo A', 'group': 'Work', 'data_ids': [item['id']]})
        assert r.status_code == 200, r.text
        demo = r.json()
        assert demo['provider'] == 'demo' and demo['status'] == 'starting' and demo['grp'] == 'Work'
        assert [d['name'] for d in demo['attached_data']] == ['Seed']
        assert demo['can_run_desktop'] is False and demo['gpu_name'] is None
        assert launched[-1] == (demo['id'], False)
        assert client.get('/api/machines').json()[0]['id'] == demo['id']
        # PATCH name, group, notes
        r = client.patch(f"/api/machines/{demo['id']}", json={'name': 'Renamed Demo', 'group': 'Lab', 'notes': 'hello'})
        assert r.status_code == 200 and r.json()['name'] == 'Renamed Demo' and r.json()['grp'] == 'Lab' and r.json()['notes'] == 'hello'
        # SSH with saved encrypted password
        pw = 'ssh-password-9876'
        r = client.post('/api/machines', json={'provider': 'ssh', 'name': 'My Server', 'host': '203.0.113.5', 'port': 2222, 'user': 'lucas', 'auth': 'password', 'password': pw})
        assert r.status_code == 200, r.text
        ssh = r.json()
        row = asyncio.run(db.one('SELECT meta FROM machines WHERE id=?', ssh['id']))
        meta = json.loads(row['meta'])
        assert 'password_enc' in meta and pw not in row['meta'] and 'password' not in meta
        assert meta['ssh_host'] == '203.0.113.5' and meta['ssh_port'] == 2222 and meta['ssh_user'] == 'lucas'
        assert pw not in r.text and 'password_enc' not in ssh['meta'] and ssh['meta'].get('has_password') is True
        # SSH with a key file
        r = client.post('/api/machines', json={'provider': 'ssh', 'name': 'Key Server', 'host': 'server.lan', 'user': 'root', 'auth': 'key', 'key_file': '~/.ssh/my_key'})
        assert r.status_code == 200, r.text
        keym = r.json()['meta']
        assert keym['ssh_port'] == 22 and keym['key_file'] == str(Path('~/.ssh/my_key').expanduser()) and keym['has_password'] is False
        # Validation errors
        assert client.post('/api/machines', json={'provider': 'ssh', 'name': 'X', 'host': '', 'user': 'u'}).status_code == 400
        assert client.post('/api/machines', json={'provider': 'ssh', 'name': 'X', 'host': 'h', 'user': 'u', 'port': 99999}).status_code == 400
        assert client.post('/api/machines', json={'provider': 'ssh', 'name': 'X', 'host': 'h', 'user': 'u', 'auth': 'password'}).status_code == 400
        assert client.post('/api/machines', json={'provider': 'nope', 'name': 'X'}).status_code == 400
        # RunPod requires an explicit price acknowledgement and ignores a client-supplied price.
        base = {'provider': 'runpod', 'name': 'GPU Box', 'gpu_id': 'A40', 'disk_gb': 40, 'price_hourly': 9.99}
        r = client.post('/api/machines', json=base)
        assert r.status_code == 400 and created_pods == []
        r = client.post('/api/machines', json=base | {'price_ack': True})
        assert r.status_code == 200, r.text
        pod = r.json()
        assert pod['provider_ref'] == 'podxyz' and pod['meta']['pod_hourly'] == 0.20 and pod['status'] == 'starting'
        assert pod['meta']['ssh_user'] == 'root' and pod['meta']['ssh_port'] == 22
        assert pod['meta']['key_file'] == str(config.SSH / 'orbit_ed25519')
        assert created_pods == [{'api_key': 'rp_test_key_12345', 'name': 'GPU Box', 'gpu_id': 'A40', 'disk_gb': 40, 'public_key': config.public_key()}]
        # List responses never expose SSH password ciphertext.
        listing_text = client.get('/api/machines').text
        assert 'password_enc' not in listing_text and pw not in listing_text and 'rp_test_key_12345' not in listing_text
        # Delete demo machine (no provider runtime)
        assert client.delete(f"/api/machines/{demo['id']}").json() == {'ok': True}
        assert client.get(f"/api/machines/{demo['id']}").status_code == 404
        # SSH test-connection returns the link's plain error and never leaks a password.
        async def fake_test(meta):
            return {'ok': False, 'message': 'SSH connection failed. Check the host, port and network.'}
        monkeypatch.setattr(main, 'ssh_test_connection', fake_test)
        r = client.post('/api/machines/test-connection', json={'host': '192.0.2.1', 'port': 22, 'user': 'u', 'auth': 'password', 'password': 'pw-not-shown-xyz'})
        assert r.status_code == 200 and r.json()['ok'] is False and 'Check the host' in r.json()['message'] and 'pw-not-shown-xyz' not in r.text


def test_runpod_creation_validation_and_rollback(db_ready, monkeypatch):
    async def setup():
        await db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('runpod_key_enc',?)", secrets_store.encrypt_text('rp_test_key_12345'))
    asyncio.run(setup())
    created, deleted = [], []
    async def fake_list_gpus(api_key=None):
        return {'gpus': [{'id': 'NVIDIA A40', 'name': 'A40', 'price': 0.20, 'live': True}], 'any_price': 0.20, 'live': True, 'error': None}
    async def fake_create_pod(api_key, name, gpu_id, disk_gb, public_key):
        created.append(name)
        return {'id': 'podfail', 'status': 'RUNNING'}
    async def fake_delete_pod(api_key, pod_id):
        deleted.append(pod_id)
    async def fail_launch(mid, resume=False):
        raise RuntimeError('launch exploded')
    monkeypatch.setattr(runpod, 'list_gpus', fake_list_gpus)
    monkeypatch.setattr(runpod, 'create_pod', fake_create_pod)
    monkeypatch.setattr(runpod, 'delete_pod', fake_delete_pod)
    monkeypatch.setattr(machines, 'launch', fail_launch)
    with TestClient(main.app, base_url='http://127.0.0.1:8766') as client:
        base = {'provider': 'runpod', 'name': 'Broken', 'gpu_id': 'A40', 'disk_gb': 40, 'price_ack': True}
        # Invalid data or GPU fails before any pod exists.
        r = client.post('/api/machines', json=base | {'data_ids': ['missing']})
        assert r.status_code == 400 and created == [] and deleted == []
        r = client.post('/api/machines', json=base | {'gpu_id': 'NOPE'})
        assert r.status_code == 400 and created == [] and deleted == []
        # A failure after pod creation deletes the pod and leaves no ghost machine row.
        r = client.post('/api/machines', json=base)
        assert r.status_code == 502 and 'exploded' in r.json()['detail']
        assert created == ['Broken'] and deleted == ['podfail']
        assert asyncio.run(db.all('SELECT id FROM machines WHERE name=?', 'Broken')) == []


def test_secrets_data_scripts_snapshot_routes(db_ready, tmp_path, monkeypatch):
    async def setup():
        await insert_machine('m1', provider='ssh', status='ready')
        src = tmp_path / 'lib.txt'
        src.write_text('library data')
        item = await library.add(src, 'Lib Item')
        return item
    item = asyncio.run(setup())
    log = []
    fake_client = FakeClient(log)
    provider = FakeProvider(asyncio.run(machines.get_machine('m1', fresh=True)), lambda *a: asyncio.sleep(0), fake_client)
    machines._providers['m1'] = provider
    with TestClient(main.app, base_url='http://127.0.0.1:8766') as client:
        # Secrets CRUD, masked responses and no plaintext in events.
        r = client.post('/api/secrets', json={'key': 'api_key', 'value': 'secret-value-9876', 'scope': {'all': True}})
        assert r.status_code == 200 and r.json()['key'] == 'API_KEY'
        sid = r.json()['id']
        listed = client.get('/api/secrets')
        assert listed.status_code == 200 and 'secret-value-9876' not in listed.text
        row = listed.json()[0]
        assert row['masked'] == '••••••••9876' and row['scope'] == {'all': True}
        r = client.patch(f'/api/secrets/{sid}', json={'value': 'replacement-4321', 'scope': {'groups': ['Lab']}})
        assert r.status_code == 200
        assert 'replacement-4321' not in client.get('/api/secrets').text
        assert 'replacement-4321' not in json.dumps(asyncio.run(db.all('SELECT text FROM events')))
        assert client.delete(f'/api/secrets/{sid}').json() == {'ok': True}
        assert client.get('/api/secrets').json() == []
        # Attach data to a running machine triggers push-data; detach triggers cleanup.
        r = client.post(f"/api/data/{item['id']}/attach", json={'machine_ids': ['m1']})
        assert r.status_code == 200 and r.json() == {'ok': True}
        assert 'manifest' in log and any(isinstance(x, tuple) and x[:2] == ('upload', 'Lib_Item') for x in log)
        assert any(e['dest'] == 'Lib_Item' for e in asyncio.run(db.all('SELECT dest FROM machine_data')))
        log.clear()
        r = client.delete(f"/api/data/{item['id']}/attach/m1")
        assert r.status_code == 200 and 'cleanup' in log
        assert not any(isinstance(x, tuple) for x in log)
        # Scripts CRUD and run: save lands on the machine before run.
        r = client.post('/api/scripts', json={'name': 'train', 'code': 'print("first")'})
        assert r.status_code == 200, r.text
        script = r.json()
        assert script['name'] == 'train.py'
        assert client.post('/api/scripts', json={'name': 'train.py', 'code': 'x'}).status_code == 409
        r2 = client.post('/api/scripts', json={'name': 'other.py', 'code': 'print(2)'})
        assert r2.status_code == 200
        r = client.post('/api/scripts', json={'id': script['id'], 'name': 'train.py', 'code': 'print("second")'})
        assert r.status_code == 200 and r.json()['code'] == 'print("second")'
        log.clear()
        r = client.post(f"/api/scripts/{script['id']}/run", json={'machine_id': 'm1', 'args': '--size 512'})
        assert r.status_code == 200 and r.json() == {'job_id': 'job-1'}
        assert log == [('script_save', 'train.py', 'print("second")'), ('script_run', 'train.py', '--size 512')]
        assert len(client.get('/api/scripts').json()) >= 3  # seeded hello.py + 2
        assert client.delete(f"/api/scripts/{r2.json()['id']}").json() == {'ok': True}
        # Snapshot workflow uses fake agent and stores inside snapshots/ only.
        log.clear()
        r = client.post('/api/machines/m1/snapshot', json={'name': 'before change'})
        assert r.status_code == 200, r.text
        snap = r.json()
        assert snap['name'] == 'before change' and snap['size_bytes'] == len(b'fake-tar-bytes') and snap['machine_id'] == 'm1'
        assert Path(snap['path']).is_relative_to(config.SNAPSHOTS)
        assert ('snapshot_make', 'before change') in log and ('snapshot_download', 'before change') in log
        snaps = client.get('/api/machines/m1/snapshots').json()
        assert [s['id'] for s in snaps] == [snap['id']]
        dl = client.get(f"/api/snapshots/{snap['id']}/download")
        assert dl.status_code == 200 and dl.content == b'fake-tar-bytes'
        r = client.post(f"/api/machines/m1/snapshot/{snap['id']}/restore")
        assert r.status_code == 200 and ('snapshot_restore', b'fake-tar-bytes') in log
        # Snapshot path outside snapshots/ is refused for download, restore and delete.
        evil = tmp_path / 'evil.tgz'
        evil.write_bytes(b'evil')
        asyncio.run(db.execute('INSERT INTO snapshots(id,machine_id,name,path,size_bytes,created_at) VALUES(?,?,?,?,?,?)',
                               'evil', 'm1', 'evil', str(evil), 4, time.time()))
        assert client.get('/api/snapshots/evil/download').status_code == 400
        assert client.post('/api/machines/m1/snapshot/evil/restore').status_code == 400
        assert client.delete('/api/snapshots/evil').status_code == 400
        assert evil.exists()
        assert client.delete(f"/api/snapshots/{snap['id']}").json() == {'ok': True}
        assert not Path(snap['path']).exists()
        # Snapshot for a different machine is not restorable.
        asyncio.run(insert_machine('m2', provider='ssh', status='ready'))
        r = client.post('/api/machines/m1/snapshot', json={'name': 's2'})
        sid2 = r.json()['id']
        assert client.post(f'/api/machines/m2/snapshot/{sid2}/restore').status_code == 404


def test_accounts_and_open_external_routes(db_ready, monkeypatch):
    calls = []
    def handler(request):
        calls.append((request.method, request.url.path, request.headers.get('authorization')))
        return httpx.Response(200, json={'id': 'x'})
    monkeypatch.setattr(runpod, 'TRANSPORT', httpx.MockTransport(handler))
    opened = []
    monkeypatch.setattr(browser.subprocess, 'Popen', lambda args, **kw: opened.append(args))
    with TestClient(main.app, base_url='http://127.0.0.1:8766') as client:
        r = client.post('/api/accounts/runpod', json={'api_key': 'rp_account_secret_5555'})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body['status'] == 'ready' and body['connected'] is True and body['public_key'].startswith('ssh-ed25519 ')
        assert calls == [('GET', '/v1/pods', 'Bearer rp_account_secret_5555')]
        assert 'rp_account_secret_5555' not in r.text
        stored = asyncio.run(db.one("SELECT value FROM settings WHERE key='runpod_key_enc'"))
        assert 'rp_account_secret_5555' not in stored['value']
        assert asyncio.run(accounts.runpod_key()) == 'rp_account_secret_5555'
        g = client.get('/api/accounts/runpod').json()
        assert g['connected'] is True and g['status'] == 'ready' and 'rp_account_secret_5555' not in json.dumps(g)
        # Failed test keeps the key but shows plain error with HTTP status.
        monkeypatch.setattr(runpod, 'TRANSPORT', httpx.MockTransport(lambda req: httpx.Response(401, json={'error': 'bad key'})))
        r = client.post('/api/accounts/runpod', json={'api_key': 'rp_bad_secret_key'})
        assert r.status_code == 200
        body = r.json()
        assert body['connected'] is False and body['status'] == 'error' and '401' in body['error'] and 'rp_bad_secret_key' not in r.text
        assert client.post('/api/accounts/runpod', json={'api_key': ''}).status_code == 400
        # GPU list route returns fallback prices when the live call fails.
        r = client.get('/api/runpod/gpus')
        assert r.status_code == 200 and len(r.json()['gpus']) == 6 and 'rp_bad_secret_key' not in r.text
        assert client.delete('/api/accounts/runpod').json()['connected'] is False
        assert asyncio.run(accounts.runpod_key()) is None
        # Open external whitelist
        for url in ('https://www.kaggle.com/code/alice/x', 'https://kaggle.com/', 'https://colab.research.google.com/drive/abc'):
            r = client.post('/api/open-external', json={'url': url})
            assert r.status_code == 200 and opened[-1] == ['open', url]
        before = len(opened)
        for bad in ('https://www.kaggle.com.evil.example/x', 'http://example.com/kaggle', 'javascript:alert(1)',
                    'file:///etc/passwd', 'https://kaggle.com@evil.example/', 'ftp://kaggle.com/x', 'https://kaggle.com:8443/x'):
            r = client.post('/api/open-external', json={'url': bad})
            assert r.status_code == 400, bad
        assert len(opened) == before
        # Colab links CRUD, validation and open via /api/open-external route.
        r = client.post('/api/notebooks/colab', json={'title': 'Bad', 'url': 'https://example.com/colab'})
        assert r.status_code == 400
        r = client.post('/api/notebooks/colab', json={'title': 'My Colab', 'url': 'https://colab.research.google.com/drive/xyz'})
        assert r.status_code == 200
        link = r.json()
        assert [l['id'] for l in client.get('/api/notebooks/colab').json()] == [link['id']]
        r = client.post(f"/api/notebooks/colab/{link['id']}/open")
        assert r.status_code == 200 and opened[-1] == ['open', 'https://colab.research.google.com/drive/xyz']
        assert client.delete(f"/api/notebooks/colab/{link['id']}").json() == {'ok': True}


def test_data_multipart_upload_route(db_ready):
    from orbit import config
    with TestClient(main.app, base_url='http://127.0.0.1:8766') as client:
        r = client.post('/api/data', data={'name': 'Uploaded', 'description': 'via form', 'path': 'a.txt'},
                        files=[('file', ('a.txt', b'hello upload', 'text/plain'))])
        assert r.status_code == 200, r.text
        item = r.json()
        assert item['name'] == 'Uploaded' and item['kind'] == 'file' and item['size_bytes'] == 12
        assert (Path(config.LIBRARY) / item['id'] / 'a.txt').read_bytes() == b'hello upload'
        # A folder submission keeps its relative paths.
        r = client.post('/api/data', data={'name': 'Folder', 'path': ['./top.txt', './sub/b.txt']},
                        files=[('file', ('top.txt', b'one', 'text/plain')), ('file', ('b.txt', b'two', 'text/plain'))])
        assert r.status_code == 200, r.text
        folder = r.json()
        assert folder['kind'] == 'folder' and folder['size_bytes'] == 6
        root = Path(config.LIBRARY) / folder['id']
        assert (root / 'top.txt').read_bytes() == b'one' and (root / 'sub' / 'b.txt').read_bytes() == b'two'
