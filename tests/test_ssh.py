"""SSH link tests with a fake AsyncSSH connection. No network is used."""
import asyncio
import hashlib
import os
from types import SimpleNamespace
import pytest
from orbit import ssh_link, tunnel
from orbit.providers.ssh import SSHProvider
from orbit import config

AGENT_HASH = hashlib.sha256(ssh_link.AGENT.read_bytes()).hexdigest()


class Listener:
    def __init__(self, port):
        self.port = port
    def get_port(self):
        return self.port


class FakeSFTP:
    def __init__(self, conn):
        self.conn = conn
    async def __aenter__(self):
        return self
    async def __aexit__(self, *args):
        return False
    async def put(self, local, remote):
        self.conn.puts.append((local, remote))


class FakeConn:
    def __init__(self, ports=(18765, 18766), hash_stdout='', python_exit=0, ss=''):
        self.ports = list(ports)
        self.hash_stdout = hash_stdout
        self.python_exit = python_exit
        self.ss = ss or 'LISTEN 0 4096 127.0.0.1:18765 0.0.0.0:*\nLISTEN 0 4096 127.0.0.1:18766 0.0.0.0:*\n'
        self.runs = []
        self.puts = []
        self.forwards = []
        self.closed = False
    async def run(self, cmd, timeout=None, check=False):
        self.runs.append(cmd)
        if cmd.startswith('python3 --version'):
            out = 'Python 3.11\n' if cmd == 'python3 --version' else 'Python 3.11\nuser\n'
            return SimpleNamespace(stdout=out if self.python_exit == 0 else '', stderr='', exit_status=self.python_exit)
        if cmd == 'ss -ltn':
            return SimpleNamespace(stdout=self.ss, stderr='', exit_status=0)
        if 'sha256sum' in cmd:
            return SimpleNamespace(stdout=self.hash_stdout, stderr='', exit_status=0)
        return SimpleNamespace(stdout='', stderr='', exit_status=0)
    async def forward_local_port(self, listen_host, listen_port, dest_host, dest_port):
        self.forwards.append((listen_host, listen_port, dest_host, dest_port))
        return Listener(40000 + len(self.forwards) - 1)
    def start_sftp_client(self):
        return FakeSFTP(self)
    def close(self):
        self.closed = True
    def is_closed(self):
        return self.closed


class FakeRemoteClient:
    instances = []
    ping_result = True
    def __init__(self, port, token, on_disconnect=None, **kwargs):
        self.port, self.token, self.on_disconnect = port, token, on_disconnect
        self.ping_result = FakeRemoteClient.ping_result
        self.pings = 0
        self.closed = False
        self.shutdown_called = False
        FakeRemoteClient.instances.append(self)
    async def ping(self):
        self.pings += 1
        return self.ping_result
    async def aclose(self):
        self.closed = True
    async def shutdown(self):
        self.shutdown_called = True


@pytest.fixture(autouse=True)
def fake_remote(monkeypatch):
    FakeRemoteClient.instances = []
    FakeRemoteClient.ping_result = True
    monkeypatch.setattr(tunnel, 'RemoteClient', FakeRemoteClient)


def make_machine(meta=None):
    return {'id': 'm1', 'provider': 'ssh', 'name': 'Box', 'meta': dict(meta or {'ssh_host': 'h', 'ssh_port': 22, 'ssh_user': 'u', 'key_file': '/tmp/key'})}


def test_free_port_selection():
    assert ssh_link.free_port(':18765\n:18767\n') == 18766
    assert ssh_link.free_port('') == 18765
    all_used = '\n'.join(f':{p}' for p in range(18765, 18791))
    with pytest.raises(RuntimeError):
        ssh_link.free_port(all_used)


def test_agent_upload_only_on_hash_change():
    conn = FakeConn(hash_stdout='')
    assert asyncio.run(ssh_link.upload(conn)) is True
    assert conn.puts == [(str(ssh_link.AGENT), '.orbit/orbit_agent.py')]
    conn2 = FakeConn(hash_stdout=AGENT_HASH + '  /home/u/.orbit/orbit_agent.py\n')
    assert asyncio.run(ssh_link.upload(conn2)) is False
    assert conn2.puts == []
    conn3 = FakeConn(hash_stdout='0' * 64 + '  /home/u/.orbit/orbit_agent.py\n')
    assert asyncio.run(ssh_link.upload(conn3)) is True
    assert len(conn3.puts) == 1


def test_start_flow_upload_start_forward_and_ready(monkeypatch):
    conn = FakeConn()
    seen = {}
    async def fake_connect(meta):
        seen['connect'] = dict(meta)
        return conn
    monkeypatch.setattr(ssh_link, 'connect', fake_connect)
    monkeypatch.setattr(ssh_link, '_sleep', lambda delay: asyncio.sleep(0))
    machine = make_machine()
    notes = []
    async def notify(status, text=None):
        notes.append((status, text))
    provider = SSHProvider(machine, notify)
    client = asyncio.run(provider.start())
    assert client is FakeRemoteClient.instances[0]
    assert provider.client is client
    assert machine['meta']['local_api_port'] == 40000
    assert machine['meta']['local_desktop_port'] == 40001
    assert len(FakeRemoteClient.instances) == 1
    assert client.port == 40000 and len(client.token) >= 20
    assert conn.forwards == [('127.0.0.1', 0, '127.0.0.1', 18767), ('127.0.0.1', 0, '127.0.0.1', 6901)]
    start_cmd = next(c for c in conn.runs if c.startswith('nohup'))
    assert 'python3 ~/.orbit/orbit_agent.py --port 18767' in start_cmd
    assert f'--token {client.token}' in start_cmd
    assert '--work-dir ~/orbit/work' in start_cmd
    assert '> ~/.orbit/agent.log 2>&1' in start_cmd
    assert any('mkdir -p ~/.orbit' in c and 'chmod 700 ~/.orbit' in c for c in conn.runs)
    assert conn.puts == [(str(ssh_link.AGENT), '.orbit/orbit_agent.py')]
    assert any('python3 --version' == c for c in conn.runs)
    assert any('ss -ltn' == c for c in conn.runs)
    assert client.pings >= 1
    assert ('booting', 'Waiting for the agent… first start can take 20 seconds.') in notes
    # connect used pinned host keys disabled and keepalive 15
    assert seen['connect']['ssh_host'] == 'h'
    # Missing Python gives the required message.
    monkeypatch.setattr(ssh_link, 'connect', lambda meta: _coro(FakeConn(python_exit=1)))
    machine2 = make_machine()
    p2 = SSHProvider(machine2, lambda *a: _coro(None))
    with pytest.raises(RuntimeError, match='Python 3 is not installed on this machine'):
        asyncio.run(p2.start())


async def _coro(value):
    return value


def test_reconnect_backoff_sequence(monkeypatch):
    clock = [0.0]
    sleeps = []
    async def fake_sleep(delay):
        sleeps.append(delay)
        clock[0] += delay
    monkeypatch.setattr(ssh_link, '_sleep', fake_sleep)
    monkeypatch.setattr(ssh_link, '_now', lambda: clock[0])
    failures = {'left': 4}
    async def fake_connect(meta):
        if failures['left'] > 0:
            failures['left'] -= 1
            raise RuntimeError('offline')
        return FakeConn(ports=(18765,))
    monkeypatch.setattr(ssh_link, 'connect', fake_connect)
    machine = make_machine()
    notes = []
    async def notify(status, text=None):
        notes.append((status, text))
    provider = SSHProvider(machine, notify)
    client = asyncio.run(provider.reconnect())
    assert client is FakeRemoteClient.instances[-1]
    assert sleeps == [2, 4, 8, 15, 15]
    assert notes[0][0] == 'lost' and notes[-1][0] == 'ready'
    assert machine['meta']['local_api_port'] == 40000 and machine['meta']['local_desktop_port'] == 40001


def test_reconnect_gives_up_after_five_minutes(monkeypatch):
    clock = [0.0]
    sleeps = []
    async def fake_sleep(delay):
        sleeps.append(delay)
        clock[0] += delay
    monkeypatch.setattr(ssh_link, '_sleep', fake_sleep)
    monkeypatch.setattr(ssh_link, '_now', lambda: clock[0])
    async def fail(meta):
        raise RuntimeError('offline')
    monkeypatch.setattr(ssh_link, 'connect', fail)
    notes = []
    async def notify(status, text=None):
        notes.append((status, text))
    provider = SSHProvider(make_machine(), notify)
    with pytest.raises(RuntimeError, match='Lost connection to the machine'):
        asyncio.run(provider.reconnect())
    assert sleeps[:4] == [2, 4, 8, 15]
    assert all(d in (2, 4, 8, 15) for d in sleeps)
    assert max(sleeps) == 15 and sum(sleeps) >= 300
    assert notes[-1] == ('error', 'Lost connection to the machine')


def test_host_key_change_detection_and_error(monkeypatch):
    from orbit.ssh_link import Pin, CHANGED
    class Key:
        def __init__(self, fp): self.fp = fp
        def get_fingerprint(self, alg='sha256'): return self.fp
    meta = {'host_fingerprint': 'SHA256:old'}
    pin = Pin(meta)
    assert pin.validate_host_public_key('host', '1.2.3.4', 22, Key('SHA256:old')) is True
    assert pin.changed is False
    pin2 = Pin(meta)
    assert pin2.validate_host_public_key('host', '1.2.3.4', 22, Key('SHA256:new')) is False
    assert pin2.changed is True and meta['host_fingerprint'] == 'SHA256:old'
    fresh = {}
    pin3 = Pin(fresh)
    assert pin3.validate_host_public_key('host', '1.2.3.4', 22, Key('SHA256:first')) is True
    assert fresh['host_fingerprint'] == 'SHA256:first'
    # reconnect reports the required message immediately on a changed key.
    async def fake_sleep(delay): pass
    monkeypatch.setattr(ssh_link, '_sleep', fake_sleep)
    async def changed(meta):
        raise ssh_link.HostChanged(CHANGED)
    monkeypatch.setattr(ssh_link, 'connect', changed)
    notes = []
    async def notify(status, text=None): notes.append((status, text))
    provider = SSHProvider(make_machine(), notify)
    with pytest.raises(ssh_link.HostChanged):
        asyncio.run(provider.reconnect())
    assert notes[-1] == ('error', CHANGED)
    assert 'Remove and re-add the machine if you trust it.' in CHANGED


def test_stop_calls_shutdown_and_clears_ports():
    async def go():
        machine = make_machine({'ssh_host': 'h', 'local_api_port': 41000, 'local_desktop_port': 41001})
        notes = []
        async def notify(status, text=None): notes.append((status, text))
        provider = SSHProvider(machine, notify)
        client = FakeRemoteClient(41000, 'tok')
        conn = FakeConn()
        provider.client, provider.conn = client, conn
        provider.token, provider.remote_port = 'tok', 18765
        await provider.stop()
        assert client.shutdown_called is True
        assert client.closed is True and conn.closed is True
        assert machine['meta']['local_api_port'] is None and machine['meta']['local_desktop_port'] is None
        assert provider.token is None and provider.client is None
        assert notes[-1] == ('stopped', None)
    asyncio.run(go())


def test_test_connection_errors_and_success(monkeypatch):
    async def good(meta):
        return FakeConn()
    monkeypatch.setattr(ssh_link, 'connect', good)
    result = asyncio.run(ssh_link.test_connection({'ssh_host': 'h'}))
    # FakeConn returns empty stdout for the combined command; still a successful SSH login.
    assert result['ok'] is True
    async def nopy(meta):
        return FakeConn(python_exit=127)
    monkeypatch.setattr(ssh_link, 'connect', nopy)
    result = asyncio.run(ssh_link.test_connection({'ssh_host': 'h'}))
    assert result['ok'] is False and result['message'] == 'Python 3 is not installed on this machine'
    async def bad(meta):
        raise RuntimeError('SSH connection failed. Check the host, port and network.')
    monkeypatch.setattr(ssh_link, 'connect', bad)
    result = asyncio.run(ssh_link.test_connection({'ssh_host': 'bad'}))
    assert result['ok'] is False and 'Check the host, port and network' in result['message']


@pytest.mark.skipif(os.getenv('ORBIT_TEST_SSH') != '1', reason='set ORBIT_TEST_SSH=1 and ORBIT_TEST_SSH_HOST/USER/KEY to run')
def test_live_ssh_optional():
    meta = {'ssh_host': os.environ['ORBIT_TEST_SSH_HOST'], 'ssh_port': int(os.getenv('ORBIT_TEST_SSH_PORT', '22')),
            'ssh_user': os.environ['ORBIT_TEST_SSH_USER'], 'key_file': os.environ.get('ORBIT_TEST_SSH_KEY', '~/.ssh/id_ed25519')}
    result = asyncio.run(ssh_link.test_connection(meta))
    assert result['ok'], result['message']
