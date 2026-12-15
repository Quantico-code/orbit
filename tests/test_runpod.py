"""RunPod REST API tests with a mocked HTTP transport. No real pods are created."""
import asyncio
import hashlib
import json
import time
import httpx
import pytest
from starlette.testclient import TestClient

from orbit import config, cost, db, machines, secrets_store
from orbit.providers import runpod
from orbit.providers.runpod import RunPodProvider


def make_transport(routes, calls=None):
    """routes maps (METHOD, path) to a response spec or a callable/sequence."""
    def handler(request: httpx.Request):
        key = (request.method, request.url.path)
        if calls is not None:
            calls.append({'method': request.method, 'path': request.url.path, 'query': dict(request.url.params),
                          'auth': request.headers.get('authorization'), 'json': json.loads(request.content) if request.content else None})
        spec = routes.get(key)
        if spec is None:
            return httpx.Response(404, json={'error': 'not mocked'})
        if callable(spec):
            spec = spec(request)
        if isinstance(spec, list):
            spec = spec.pop(0) if len(spec) > 1 else spec[0]
        if isinstance(spec, httpx.Response):
            return spec
        status = spec.pop('_status', 200) if isinstance(spec, dict) else 200
        return httpx.Response(status, json=spec)
    return httpx.MockTransport(handler)


class FakeRC:
    def __init__(self):
        self.closed = False
        self.shutdown_called = False
    async def aclose(self):
        self.closed = True
    async def shutdown(self):
        self.shutdown_called = True


def test_check_and_gpu_prices(monkeypatch):
    calls = []
    routes = {
        ('GET', '/v1/pods'): {'id': 'ok'},
        ('GET', '/v1/gpus'): {'gpus': [
            {'id': 'NVIDIA GeForce RTX 4090', 'displayName': 'RTX 4090', 'securePrice': 0.44, 'communityPrice': 0.34},
            {'id': 'NVIDIA L4', 'displayName': 'L4', 'pricePerHour': 0.27},
        ]},
    }
    monkeypatch.setattr(runpod, 'TRANSPORT', make_transport(routes, calls))
    res = asyncio.run(runpod.check('rp_key_12345'))
    assert res['status'] == 'ready'
    first = calls[0]
    assert first['path'] == '/v1/pods' and first['query'] == {'limit': '1'} and first['auth'] == 'Bearer rp_key_12345'
    listing = asyncio.run(runpod.list_gpus('rp_key_12345'))
    assert listing['live'] is True
    by_name = {g['name']: g for g in listing['gpus']}
    assert by_name['RTX 4090']['price'] == 0.34 and by_name['RTX 4090']['id'] == 'NVIDIA GeForce RTX 4090'
    assert by_name['L4']['price'] == 0.27 and by_name['L4']['live'] is True
    assert by_name['A40']['price'] == 0.20  # static fallback for GPUs not in the live reply
    assert listing['any_price'] == 0.16
    # Error carries HTTP status, not secrets.
    monkeypatch.setattr(runpod, 'TRANSPORT', make_transport({('GET', '/v1/pods'): {'_status': 401, 'error': 'invalid key'}}))
    res = asyncio.run(runpod.check('rp_key_12345'))
    assert res['status'] == 'error' and res['http_status'] == 401 and '401' in res['error']
    # Offline uses fallback list and still labels prices.
    listing = asyncio.run(runpod.list_gpus(None))
    assert listing['live'] is False and len(listing['gpus']) == 6
    assert all(g['price'] > 0 for g in listing['gpus'])


def test_create_payload_fields():
    payload = runpod.create_payload('my-box', 'RTX 4090', 40, 'ssh-ed25519 AAAA')
    assert payload == {
        'name': 'orbit-my-box',
        'imageName': 'runpod/pytorch:2.4.0-py3.11-cuda12.1.1-devel-ubuntu22.04',
        'gpuTypeIds': ['NVIDIA GeForce RTX 4090'], 'gpuCount': 1, 'containerDiskInGb': 40, 'volumeInGb': 0,
        'ports': ['22/tcp'], 'env': {'PUBLIC_KEY': 'ssh-ed25519 AAAA'},
    }
    any_payload = runpod.create_payload('auto', 'any', 60, 'pub')
    assert 'gpuTypeIds' not in any_payload and any_payload['containerDiskInGb'] == 60 and any_payload['name'] == 'orbit-auto'


def test_api_requires_price_ack_and_sends_create_payload(db_ready, monkeypatch):
    from orbit import main
    async def setup_key():
        await db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('runpod_key_enc',?)", secrets_store.encrypt_text('rp_test_key_12345'))
    asyncio.run(setup_key())
    calls = []
    routes = {
        ('GET', '/v1/gpus'): {'gpus': [{'id': 'NVIDIA GeForce RTX 4090', 'displayName': 'RTX 4090', 'securePrice': 0.34}]},
        ('POST', '/v1/pods'): lambda req: {'id': 'pod123', 'desiredStatus': 'RUNNING'},
    }
    monkeypatch.setattr(runpod, 'TRANSPORT', make_transport(routes, calls))
    launched = []
    async def fake_launch(mid, resume=False):
        launched.append((mid, resume))
    monkeypatch.setattr(machines, 'launch', fake_launch)
    with TestClient(main.app, base_url='http://127.0.0.1:8766') as client:
        base = {'provider': 'runpod', 'name': 'Trainer', 'gpu_id': 'RTX 4090', 'disk_gb': 40, 'price_hourly': 0.99}
        r = client.post('/api/machines', json=base)
        assert r.status_code == 400 and 'price' in r.json()['detail'].lower()
        assert calls == []
        r = client.post('/api/machines', json=base | {'price_ack': False})
        assert r.status_code == 400 and calls == []
        r = client.post('/api/machines', json=base | {'disk_gb': 10, 'price_ack': True})
        assert r.status_code == 400 and calls == []
        # Unsupported GPU ids are rejected before a pod is created.
        r = client.post('/api/machines', json=base | {'price_ack': True, 'gpu_id': 'NOT_A_GPU'})
        assert r.status_code == 400 and not any(c['method'] == 'POST' for c in calls)
        r = client.post('/api/machines', json=base | {'price_ack': True})
        assert r.status_code == 200, r.text
        machine = r.json()
        # The server resolves the live price and ignores the client-supplied estimate.
        assert machine['provider_ref'] == 'pod123' and machine['meta']['pod_hourly'] == 0.34
        assert machine['meta']['ssh_user'] == 'root' and machine['meta']['key_file'] == str(config.SSH / 'orbit_ed25519')
        assert machine['status'] == 'starting' and machine['can_run_desktop'] is True
        price_calls = [c for c in calls if c['method'] == 'GET' and c['path'] == '/v1/gpus']
        post_calls = [c for c in calls if c['method'] == 'POST' and c['path'] == '/v1/pods']
        assert len(price_calls) == 2 and len(post_calls) == 1
        sent = post_calls[0]['json']
        assert sent['name'] == 'orbit-Trainer'
        assert sent['imageName'] == 'runpod/pytorch:2.4.0-py3.11-cuda12.1.1-devel-ubuntu22.04'
        assert sent['gpuTypeIds'] == ['NVIDIA GeForce RTX 4090'] and sent['gpuCount'] == 1
        assert sent['containerDiskInGb'] == 40 and sent['volumeInGb'] == 0 and sent['ports'] == ['22/tcp']
        assert sent['env']['PUBLIC_KEY'] == config.public_key()
        assert post_calls[0]['auth'] == 'Bearer rp_test_key_12345'
        assert launched and launched[-1][1] is False


def test_polling_until_ssh_info_and_timeout(monkeypatch):
    calls = []
    states = [
        {'id': 'pod1', 'desiredStatus': 'RUNNING', 'publicIp': None},
        {'id': 'pod1', 'desiredStatus': 'RUNNING', 'status': 'RUNNING', 'publicIp': '203.0.113.9', 'portMappings': {'22': 2222}},
    ]
    monkeypatch.setattr(runpod, 'TRANSPORT', make_transport({('GET', '/v1/pods/pod1'): states}, calls))
    sleep_calls = []
    async def no_sleep(delay):
        sleep_calls.append(delay)
    monkeypatch.setattr(runpod, '_sleep', no_sleep)
    machine = {'id': 'm1', 'provider': 'runpod', 'status': 'booting', 'meta': {'pod_id': 'pod1'}}
    notes = []
    async def notify(status, text=None):
        notes.append((status, text))
    provider = RunPodProvider(machine, notify, 'key', 'pub')
    opened = []
    fake = FakeRC()
    async def fake_open():
        opened.append(True)
        provider.meta['local_api_port'] = 55001
        provider.meta['local_desktop_port'] = 55002
        provider.client = fake
        return fake
    provider._open = fake_open
    result = asyncio.run(provider.start())
    assert result is fake and opened == [True]
    assert [c['path'] for c in calls] == ['/v1/pods/pod1', '/v1/pods/pod1']
    assert sleep_calls == [runpod.POLL_INTERVAL]
    assert machine['meta']['ssh_host'] == '203.0.113.9' and machine['meta']['ssh_port'] == 2222 and machine['meta']['ssh_user'] == 'root'
    assert notes == [('booting', 'Container starting…'), ('booting', 'Waiting for SSH…')]
    assert machine['meta']['local_api_port'] == 55001


def test_timeout_sets_error_with_pod_id(monkeypatch):
    calls = []
    monkeypatch.setattr(runpod, 'TRANSPORT', make_transport({('GET', '/v1/pods/pod1'): {'id': 'pod1', 'desiredStatus': 'RUNNING', 'publicIp': None}}, calls))
    monkeypatch.setattr(runpod, 'BOOT_TIMEOUT', 0)
    machine = {'id': 'm1', 'provider': 'runpod', 'status': 'booting', 'meta': {'pod_id': 'pod1'}}
    notes = []
    async def notify(status, text=None):
        notes.append((status, text))
    provider = RunPodProvider(machine, notify, 'key', 'pub')
    with pytest.raises(RuntimeError, match='pod1'):
        asyncio.run(provider.start())
    assert notes[-1][0] == 'error' and 'pod1' in notes[-1][1] and 'billing' in notes[-1][1]
    assert machine.get('provider_ref') is None or machine.get('provider_ref') == 'pod1'


def test_stop_start_delete_endpoints_and_resume(monkeypatch):
    calls = []
    routes = {
        ('POST', '/v1/pods/pod1/stop'): {},
        ('POST', '/v1/pods/pod1/start'): {},
        ('GET', '/v1/pods/pod1'): {'id': 'pod1', 'status': 'RUNNING', 'publicIp': '198.51.100.7', 'portMappings': {'22/tcp': '3333'}},
        ('DELETE', '/v1/pods/pod1'): httpx.Response(204),
    }
    monkeypatch.setattr(runpod, 'TRANSPORT', make_transport(routes, calls))
    async def no_sleep(delay): pass
    monkeypatch.setattr(runpod, '_sleep', no_sleep)
    notes = []
    async def notify(status, text=None):
        notes.append((status, text))
    machine = {'id': 'm1', 'provider': 'runpod', 'status': 'ready', 'meta': {'pod_id': 'pod1', 'local_api_port': 40000, 'local_desktop_port': 40001}}
    provider = RunPodProvider(machine, notify, 'key', 'pub')
    provider.client = FakeRC()

    async def go():
        await provider.stop()
        assert calls[-1]['method'] == 'POST' and calls[-1]['path'] == '/v1/pods/pod1/stop'
        assert provider.client is None and machine['meta']['local_api_port'] is None and machine['meta']['local_desktop_port'] is None
        assert notes[-1] == ('stopped', None)
        # Starting a stopped machine resumes the same pod, waits for SSH, then opens SSH again.
        opened = []
        async def fake_open():
            opened.append(True)
            provider.client = FakeRC()
            return provider.client
        provider._open = fake_open
        await provider.start(resume=True)
        assert calls[-2]['path'] == '/v1/pods/pod1/start' and calls[-2]['method'] == 'POST'
        assert calls[-1]['method'] == 'GET' and calls[-1]['path'] == '/v1/pods/pod1'
        assert opened == [True]
        assert machine['meta']['ssh_host'] == '198.51.100.7' and machine['meta']['ssh_port'] == 3333
    asyncio.run(go())
    calls.clear()
    asyncio.run(provider.delete())
    assert [(c['method'], c['path']) for c in calls] == [('DELETE', '/v1/pods/pod1')]


def test_cost_accumulates_with_fake_clock(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(cost, '_now', lambda: clock[0])
    machine = {'provider': 'runpod', 'status': 'booting', 'meta': {'pod_hourly': 0.34, 'cost_seconds': 0}}
    cost.update(machine)
    clock[0] += 600
    cost.update(machine)
    assert abs(machine['meta']['cost_seconds'] - 600) < 1e-6
    machine['status'] = 'ready'
    clock[0] += 3000
    cost.update(machine)
    assert abs(machine['meta']['cost_seconds'] - 3600) < 1e-6
    info = cost.describe(machine)
    assert info['seconds'] == 3600 and abs(info['total'] - 0.34) < 0.001 and info['estimated'] is True
    # Pods that error or lose their SSH link may still bill, so the estimate keeps running.
    machine['status'] = 'error'
    clock[0] += 900
    cost.update(machine)
    assert abs(machine['meta']['cost_seconds'] - 4500) < 1e-6 and 'cost_since' in machine['meta']
    machine['status'] = 'lost'
    clock[0] += 900
    cost.update(machine)
    assert abs(machine['meta']['cost_seconds'] - 5400) < 1e-6 and 'cost_since' in machine['meta']
    clock[0] += 1800
    machine['status'] = 'stopped'
    cost.update(machine)
    assert abs(machine['meta']['cost_seconds'] - 7200) < 1e-6
    assert 'cost_since' not in machine['meta']
    assert abs(cost.describe(machine)['total'] - 0.68) < 0.001
    clock[0] += 5000
    cost.update(machine)
    assert abs(machine['meta']['cost_seconds'] - 7200) < 1e-6
    # SSH and demo machines have no cost.
    assert cost.describe({'provider': 'ssh', 'status': 'ready', 'meta': {'pod_hourly': 9}})['total'] == 0
    assert cost.line(machine).startswith('Runs about $0.34/hr') and 'estimated' in cost.line(machine)
