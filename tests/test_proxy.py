"""WebSocket event push, exec proxying, open-external whitelist and terminal proxy auth."""
import asyncio
import json
import pytest
from starlette.testclient import TestClient

from orbit import browser, config, db, events, machines, main, ssh_link
from orbit.ssh_link import SSHLink


class FakeClient:
    def __init__(self):
        self.calls = []
        self.token = 'agent-token-secret'
        self.ws_url = 'ws://127.0.0.1:1/api/ws/term'

    async def exec(self, cmd, cwd=None, timeout_s=120, use_secrets=True):
        self.calls.append(('exec', cmd, cwd, timeout_s, use_secrets))
        return {'stdout': 'exec-ok', 'stderr': '', 'exit_code': 0, 'duration_s': 0.01}


class FakeProvider:
    can_run_desktop = True

    def __init__(self, machine, notify):
        self.machine = machine
        self.notify = notify
        self.client = FakeClient()

    async def stop(self):
        await self.notify('stopped', None)

    async def delete(self):
        await self.stop()


@pytest.fixture(autouse=True)
def runtime(db_ready, monkeypatch):
    machines._providers.clear()
    async def setup():
        await db.execute("INSERT INTO machines(id,name,provider,status,meta,created_at,work_dir) VALUES(?,?,?,?,?,?,?)",
                         'p1', 'Proxy Box', 'ssh', 'ready', '{}', 0, '/home/u/orbit/work')
    asyncio.run(setup())
    machine = asyncio.run(machines.get_machine('p1', fresh=True))
    provider = FakeProvider(machine, machines.make_notify(machine))
    machines._providers['p1'] = provider
    yield provider
    machines._providers.clear()


def test_loopback_host_origin_and_websocket_trust():
    with TestClient(main.app, base_url='http://127.0.0.1:8766') as client:
        assert client.get('/api/status').status_code == 200
        assert client.get('/api/status', headers={'host': 'evil.example:8766'}).status_code == 400
        # Unsafe requests from another website are refused, while the app's own origin is accepted.
        assert client.post('/api/machines', json={}, headers={'origin': 'https://evil.example'}).status_code == 403
        assert client.post('/api/machines', json={}, headers={'origin': 'http://127.0.0.1:8766'}).status_code == 400
        # WebSockets get the same Host and Origin checks (DNS rebinding and cross-site pages).
        with pytest.raises(Exception):
            with client.websocket_connect('ws://127.0.0.1:8766/ws/events', headers={'host': 'evil.example'}):
                pass
        with pytest.raises(Exception):
            with client.websocket_connect('ws://127.0.0.1:8766/ws/events', headers={'origin': 'https://evil.example'}):
                pass


def test_exec_route_uses_local_client_without_exposing_token():
    with TestClient(main.app, base_url='http://127.0.0.1:8766') as client:
        r = client.post('/api/machines/p1/exec', json={'cmd': 'echo hi', 'cwd': '/tmp', 'timeout_s': 5, 'use_secrets': False})
        assert r.status_code == 200 and r.json()['stdout'] == 'exec-ok'
        assert machines._providers['p1'].client.calls == [('exec', 'echo hi', '/tmp', 5, False)]
        assert 'agent-token-secret' not in r.text
        assert client.post('/api/machines/missing/exec', json={'cmd': 'ls'}).status_code == 404
        r = client.get('/api/machines/p1/sys')
        # FakeClient has no sys; a missing method surfaces as an error, never a crash.
        assert r.status_code == 502


def test_events_websocket_push_and_events_history():
    with TestClient(main.app, base_url='http://127.0.0.1:8766') as client:
        with client.websocket_connect('ws://127.0.0.1:8766/ws/events') as ws:
            client.portal.call(events.emit, 'status', 'hello from event', 'p1')
            event = ws.receive_json()
            assert event['kind'] == 'status' and event['text'] == 'hello from event' and event['machine_id'] == 'p1'
            assert 'ts' in event
            # Event storage and filters
            history = client.get('/api/events', params={'machine_id': 'p1', 'limit': 5}).json()
            assert any(e['text'] == 'hello from event' for e in history)
            # Secret values are masked before reaching the websocket.
            from orbit import secrets_store
            client.portal.call(secrets_store.save, 'WS_KEY', 'ws-secret-54321', {'all': True})
            client.portal.call(events.emit, 'warning', 'leaked ws-secret-54321 here', 'p1')
            masked = ws.receive_json()
            assert 'ws-secret-54321' not in json.dumps(masked) and '••••' in masked['text']


def test_open_external_rejects_non_whitelisted_hosts():
    with TestClient(main.app, base_url='http://127.0.0.1:8766') as client:
        for url in ('https://evil.example/', 'https://www.kaggle.com.evil.example/', 'https://colab.research.google.com.evil.example/',
                    'https://www.kaggle.com@evil.example/', 'javascript:alert(1)', 'data:text/html,hi'):
            r = client.post('/api/open-external', json={'url': url})
            assert r.status_code == 400, url
        # Allowlist check is also available as a pure function.
        assert browser.check_url('https://www.kaggle.com/code/x') == 'https://www.kaggle.com/code/x'
        with pytest.raises(ValueError):
            browser.check_url('https://evil.example/kaggle')


def test_terminal_websocket_does_not_leak_token_and_reports_offline(monkeypatch):
    with TestClient(main.app, base_url='http://127.0.0.1:8766') as client:
        # No provider: the error frame is plain and the socket closes cleanly.
        saved = machines._providers.pop('p1')
        try:
            with client.websocket_connect('ws://127.0.0.1:8766/ws/term/p1') as ws:
                first = ws.receive_json()
                assert first['type'] == 'out' and 'not connected' in first['data'].lower()
                second = ws.receive_json()
                assert second == {'type': 'exit', 'code': 1}
        finally:
            machines._providers['p1'] = saved
        # Proxy path: patch websockets.connect to a tiny in-memory upstream.
        import websockets
        class Upstream:
            def __init__(self):
                self.sent = []
                self.incoming = asyncio.Queue()
                self.incoming.put_nowait(json.dumps({'type': 'out', 'data': 'hello terminal'}))
            async def send(self, msg):
                self.sent.append(msg)
                if '"in"' in msg:
                    await self.incoming.put(json.dumps({'type': 'out', 'data': 'echoed'}))
            def __aiter__(self):
                return self
            async def __anext__(self):
                item = await self.incoming.get()
                if item is None:
                    raise StopAsyncIteration
                return item
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False
        captured = {}
        class Connect:
            def __init__(self, url, additional_headers=None, **kw):
                captured['url'] = url
                captured['headers'] = additional_headers
                captured['upstream'] = Upstream()
            async def __aenter__(self):
                return captured['upstream']
            async def __aexit__(self, *a):
                return False
        monkeypatch.setattr(websockets, 'connect', lambda url, **kw: Connect(url, **kw))
        with client.websocket_connect('ws://127.0.0.1:8766/ws/term/p1') as ws:
            first = ws.receive_json()
            assert first == {'type': 'out', 'data': 'hello terminal'}
            ws.send_text(json.dumps({'type': 'in', 'data': 'echo hi\r'}))
            second = ws.receive_json()
            assert second == {'type': 'out', 'data': 'echoed'}
            assert captured['url'] == 'ws://127.0.0.1:1/api/ws/term'
            assert captured['headers'] == {'X-Orbit-Token': 'agent-token-secret'}
            captured['upstream'].incoming.put_nowait(None)


def test_status_route_shape():
    with TestClient(main.app, base_url='http://127.0.0.1:8766') as client:
        r = client.get('/api/status')
        assert r.status_code == 200
        data = r.json()
        assert data['version'] == config.VERSION
        assert {'kaggle', 'runpod'} <= set(data['accounts'])
        assert 'total' in data['machines'] and 'notebook_runs_active' in data
        r = client.get('/')
        assert r.status_code == 200 and '<div id="app"' in r.text or 'Orbit' in r.text
        assert client.get('/api/settings').json()['default_group'] == 'Default'
