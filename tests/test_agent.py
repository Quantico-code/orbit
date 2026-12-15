"""Starts the real standalone agent on loopback. No accounts, GPU or external network."""
import io
import json
import os
import socket
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / 'agent' / 'orbit_agent.py'
PORT = 18766
TOKEN = 't'
BASE = f'http://127.0.0.1:{PORT}'
HEADERS = {'X-Orbit-Token': TOKEN}


@pytest.fixture(scope='module')
def agent(tmp_path_factory):
    tmp = tmp_path_factory.mktemp('agent')
    work = tmp / 'work'
    env = dict(os.environ, ORBIT_STATE_DIR=str(tmp / 'state'), ORBIT_DEMO='1')
    proc = subprocess.Popen([sys.executable, str(AGENT), '--port', str(PORT), '--token', TOKEN, '--work-dir', str(work)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, text=True)
    client = httpx.Client(base_url=BASE, headers=HEADERS, timeout=10, trust_env=False)
    for _ in range(100):
        try:
            if client.get('/api/ping').status_code == 200:
                break
        except Exception:
            if proc.poll() is not None:
                raise AssertionError('agent exited: ' + proc.stdout.read()[-1000:])
        time.sleep(0.1)
    else:
        raise AssertionError('agent did not start')
    yield client, work, tmp
    try:
        client.post('/api/shutdown')
    except Exception:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    client.close()


def test_ping_and_auth(agent):
    client, work, tmp = agent
    assert client.get('/api/ping').json() == {'ok': True, 'version': '1'}
    assert httpx.get(BASE + '/api/sys', trust_env=False).status_code == 401
    assert httpx.get(BASE + '/api/sys', headers={'X-Orbit-Token': 'wrong'}, trust_env=False).status_code == 401


def test_sys_shape(agent):
    client, work, tmp = agent
    data = client.get('/api/sys').json()
    for key in ('hostname', 'provider', 'os', 'python', 'uptime_s', 'cpu_percent', 'cores', 'ram_used_mb', 'ram_total_mb',
                'disk_used_gb', 'disk_total_gb', 'work_dir', 'inputs_dir', 'desktop', 'secret_keys', 'gpu', 'nvidia_smi_ok'):
        assert key in data
    assert data['work_dir'] == str(work)
    assert isinstance(data['gpu'], list)
    assert isinstance(data['secret_keys'], list)


def test_exec_and_timeout(agent):
    client, work, tmp = agent
    result = client.post('/api/exec', json={'cmd': 'echo hello; echo bad >&2; exit 3'}).json()
    assert result['stdout'].strip() == 'hello'
    assert result['stderr'].strip() == 'bad'
    assert result['exit_code'] == 3
    timed = client.post('/api/exec', json={'cmd': 'sleep 5', 'timeout_s': 1}).json()
    assert timed['exit_code'] == 124
    assert 'Timed out' in timed['stderr']


def test_files(agent):
    client, work, tmp = agent
    f = work / 'hello.txt'
    assert client.put('/api/file', params={'path': str(f)}, content=b'hi there').json()['ok']
    assert client.get('/api/file', params={'path': str(f)}).json()['content'] == 'hi there'
    listed = client.get('/api/files', params={'path': str(work)}).json()
    assert any(e['name'] == 'hello.txt' and e['is_text'] for e in listed['entries'])
    # JSON write also works
    assert client.put('/api/file', params={'path': str(work / 'sub' / 'new.txt')}, json={'content': 'json!'}).json()['ok']
    assert (work / 'sub' / 'new.txt').read_text() == 'json!'
    # Protected system paths refuse writes
    for p in ('/etc/orbit-test', '/usr/orbit-test', '/bin/orbit-test'):
        assert client.put('/api/file', params={'path': p}, content=b'x').status_code == 403
    assert client.put('/api/file', params={'path': str(work / 'inputs' / 'x.txt')}, content=b'x').status_code == 403
    assert client.post('/api/mkdir', json={'path': str(work / 'newdir')}).json()['ok']
    assert client.post('/api/rename', json={'from': str(work / 'newdir'), 'to': str(work / 'renamed')}).json()['ok']
    assert (work / 'renamed').is_dir()
    assert client.request('DELETE', '/api/file', params={'path': str(work / 'renamed')}).json()['ok']
    assert not (work / 'renamed').exists()
    # upload
    upload = client.post('/api/upload', params={'path': str(work)}, files={'file': ('up.txt', b'uploaded')}).json()
    assert upload['ok'] and (work / 'up.txt').read_text() == 'uploaded'


def test_jobs(agent):
    client, work, tmp = agent
    jid = client.post('/api/jobs', json={'cmd': 'echo one; sleep 0.5; echo two'}).json()['job_id']
    for _ in range(50):
        job = client.get(f'/api/jobs/{jid}').json()
        if not job['running']:
            break
        time.sleep(0.1)
    assert job['exit_code'] == 0
    assert job['output'][:2] == ['one', 'two']
    # stopped job
    jid2 = client.post('/api/jobs', json={'cmd': 'sleep 30'}).json()['job_id']
    time.sleep(0.2)
    assert client.post(f'/api/jobs/{jid2}/stop').json()['ok']
    for _ in range(30):
        if not client.get(f'/api/jobs/{jid2}').json()['running']:
            break
        time.sleep(0.1)
    assert client.get(f'/api/jobs/{jid2}').json()['exit_code'] != 0


def test_desktop_and_apps_status(agent):
    client, work, tmp = agent
    desktop = client.get('/api/desktop').json()
    assert desktop['installed'] is False and desktop['running'] is False
    assert client.post('/api/desktop/start', json={'geometry': '1600x900'}).status_code == 400
    apps = client.get('/api/apps').json()
    assert {a['id'] for a in apps} == {'desktop', 'ollama', 'lmstudio', 'blender', 'comfyui'}
    assert all({'id', 'name', 'installed', 'description'} <= set(a) for a in apps)
    # Demo install reports failure in the job
    jid = client.post('/api/apps/ollama/install').json()['job_id']
    for _ in range(30):
        job = client.get(f'/api/jobs/{jid}').json()
        if not job['running']:
            break
        time.sleep(0.1)
    assert job['exit_code'] != 0
    assert 'demo machine' in '\n'.join(job['output']).lower()


def test_scripts(agent):
    client, work, tmp = agent
    assert client.post('/api/scripts/save', json={'name': 'hi', 'code': 'import sys\nprint("hello", *sys.argv[1:])\n'}).json()['ok']
    assert (work / 'scripts' / 'hi.py').is_file()
    listed = client.get('/api/scripts').json()
    assert {'name': 'hi'} in listed
    jid = client.post('/api/scripts/run', json={'name': 'hi', 'args': 'a b'}).json()['job_id']
    for _ in range(50):
        job = client.get(f'/api/jobs/{jid}').json()
        if not job['running']:
            break
        time.sleep(0.1)
    assert job['exit_code'] == 0
    assert 'hello a b' in '\n'.join(job['output'])
    # arguments are not re-interpreted by the shell
    jid = client.post('/api/scripts/run', json={'name': 'hi', 'args': '; touch hacked'}).json()['job_id']
    for _ in range(30):
        if not client.get(f'/api/jobs/{jid}').json()['running']:
            break
        time.sleep(0.1)
    assert not (work / 'hacked').exists()
    assert not (work / 'scripts' / 'hacked').exists()
    assert client.delete('/api/scripts', params={'name': 'hi'}).json()['ok']
    assert client.get('/api/scripts').json() == []


def test_secrets_env_and_redaction(agent):
    client, work, tmp = agent
    result = client.post('/api/secrets', json={'env': {'TEST_KEY': 'hunter2xyz', 'OTHER': "a'b c"}}).json()
    assert result == {'count': 2}
    assert client.get('/api/secrets').json() == {'keys': ['OTHER', 'TEST_KEY']}
    state = tmp / 'state'
    assert (state / 'env').stat().st_mode & 0o777 == 0o600
    assert "hunter2xyz" not in client.get('/api/secrets').text
    envfile = (state / 'env').read_text()
    import shlex
    assert f"export TEST_KEY={shlex.quote('hunter2xyz')}" in envfile
    assert f"export OTHER={shlex.quote(chr(97) + chr(39) + 'b c')}" in envfile
    # Jobs get secrets. Output is redacted.
    jid = client.post('/api/jobs', json={'cmd': 'echo "value=$TEST_KEY"; echo "other=$OTHER"'}).json()['job_id']
    for _ in range(50):
        job = client.get(f'/api/jobs/{jid}').json()
        if not job['running']:
            break
        time.sleep(0.1)
    joined = '\n'.join(job['output'])
    assert 'hunter2xyz' not in joined
    assert 'value=••••' in joined
    assert 'a\'b c' not in joined
    # exec without secrets does not see it.
    plain = client.post('/api/exec', json={'cmd': 'printf "%s" "${TEST_KEY:-missing}"', 'use_secrets': False}).json()
    assert plain['stdout'] == 'missing'
    # Replacing removes deleted names.
    assert client.post('/api/secrets', json={'env': {'ONLY': 'x'}}).json() == {'count': 1}
    assert client.get('/api/secrets').json() == {'keys': ['ONLY']}
    assert 'TEST_KEY' not in (state / 'env').read_text()
    # restore for later tests (none rely on values)


def test_inputs_layout(agent):
    client, work, tmp = agent
    inputs = work / 'inputs'
    assert client.post('/api/inputs/folder', json={'dest': 'my-data'}).json()['ok']
    r = client.post('/api/inputs/file', params={'dest': 'my-data', 'path': 'sub/a.txt'}, files={'file': ('a.txt', b'abc')}).json()
    assert r['ok'] and len(r['sha256']) == 64
    assert (inputs / 'my-data' / 'sub' / 'a.txt').read_bytes() == b'abc'
    manifest = client.get('/api/inputs/manifest').json()
    assert manifest['items']['my-data']['sub/a.txt'] == r['sha256']
    assert client.post('/api/inputs/file', params={'dest': '..', 'path': 'x'}, files={'file': ('x', b'x')}).status_code == 400
    assert client.post('/api/inputs/file', params={'dest': 'my-data', 'path': '../x'}, files={'file': ('x', b'x')}).status_code == 400
    assert client.post('/api/inputs/file', params={'dest': 'a/b', 'path': 'x'}, files={'file': ('x', b'x')}).status_code == 400
    listed = client.get('/api/inputs').json()
    assert listed == [{'dest': 'my-data', 'files': 1, 'size_bytes': 3}]
    # Add an extra and clean it up while keeping sub/a.txt
    client.post('/api/inputs/file', params={'dest': 'my-data', 'path': 'extra/b.txt'}, files={'file': ('b.txt', b'z')})
    cleaned = client.post('/api/inputs/cleanup', json={'keep': {'my-data': ['sub/a.txt']}}).json()
    assert cleaned['ok'] and not (inputs / 'my-data' / 'extra').exists()
    assert (inputs / 'my-data' / 'sub' / 'a.txt').is_file()
    # Detaching everything cleans the folder
    client.post('/api/inputs/cleanup', json={'keep': {}})
    assert not (inputs / 'my-data').exists()


def _make_tar(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tf:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_snapshot_roundtrip_and_traversal(agent):
    client, work, tmp = agent
    (work / 'snapfile.txt').write_text('original')
    assert client.post('/api/snapshot', json={'name': 'test'}).json()['ok']
    archive = client.get('/api/snapshot/download', params={'name': 'test'}).content
    assert len(archive) > 20
    (work / 'snapfile.txt').write_text('changed')
    restored = client.post('/api/snapshot/restore', content=archive).json()
    assert restored['ok'] and restored['files'] >= 1
    assert (work / 'snapfile.txt').read_text() == 'original'
    # traversal rejected and nothing written
    bad = _make_tar([('../escape.txt', b'no')])
    r = client.post('/api/snapshot/restore', content=bad)
    assert r.status_code == 400
    assert not (work.parent / 'escape.txt').exists()
    bad_abs = _make_tar([('/tmp/orbit-absolute-evil.txt', b'no')])
    assert client.post('/api/snapshot/restore', content=bad_abs).status_code == 400
    assert not Path('/tmp/orbit-absolute-evil.txt').exists()


def test_ws_terminal(agent):
    from websockets.sync.client import connect
    client, work, tmp = agent
    with connect(f'ws://127.0.0.1:{PORT}/api/ws/term', additional_headers=HEADERS, open_timeout=5) as ws:
        ws.send(json.dumps({'type': 'resize', 'cols': 100, 'rows': 30}))
        ws.send(json.dumps({'type': 'in', 'data': 'echo term_ok_123\r'}))
        output = ''
        deadline = time.time() + 8
        while 'term_ok_123' not in output.replace('\r', '') or output.count('term_ok_123') < 2:
            if time.time() > deadline:
                break
            try:
                msg = json.loads(ws.recv(timeout=1))
                if msg.get('type') == 'out':
                    output += msg['data']
            except TimeoutError:
                pass
        assert 'term_ok_123' in output
        assert output.count('term_ok_123') >= 2
    # Second terminal works too.
    with connect(f'ws://127.0.0.1:{PORT}/api/ws/term', additional_headers=HEADERS, open_timeout=5) as ws:
        assert ws is not None
