"""A machine's pinned SSH session and its two loopback forwards."""
import asyncio
import hashlib
import re
import secrets
import time
from contextlib import suppress
from pathlib import Path

import asyncssh
from . import config

AGENT = config.AGENT
CHANGED = "The machine's SSH key changed. Remove and re-add the machine if you trust it."
_sleep = asyncio.sleep
_now = time.monotonic
KEEPALIVE = 15
BOOT_TIMEOUT = 60


class HostChanged(RuntimeError):
    pass


class Pin(asyncssh.SSHClient):
    def __init__(self, meta):
        self.meta = meta
        self.fingerprint = None
        self.changed = False

    def validate_host_public_key(self, host, addr, port, key):
        fingerprint = key.get_fingerprint('sha256')
        self.fingerprint = fingerprint
        known = self.meta.get('host_fingerprint')
        if known and known != fingerprint:
            self.changed = True
            return False
        if not known:
            self.meta['host_fingerprint'] = fingerprint
        return True


async def connect(meta):
    pin = Pin(meta)
    options = dict(client_keys=[str(Path(meta.get('key_file') or '~/.ssh/id_ed25519').expanduser())])
    if meta.get('password_enc') or meta.get('password'):
        from .secrets_store import decrypt_text
        try:
            password = meta.get('password') or decrypt_text(meta['password_enc'])
        except Exception:
            raise RuntimeError('Could not read the saved SSH password. Remove and re-add the machine.') from None
        options = dict(client_keys=[], password=password)
    try:
        return await asyncssh.connect(
            str(meta['ssh_host']), int(meta.get('ssh_port') or 22), username=str(meta.get('ssh_user') or ''),
            known_hosts=(), client_factory=lambda: pin, agent_path=None, config=None,
            connect_timeout=15, keepalive_interval=KEEPALIVE, keepalive_count_max=3, **options)
    except Exception as exc:
        if pin.changed:
            raise HostChanged(CHANGED) from None
        if isinstance(exc, HostChanged):
            raise
        if isinstance(exc, asyncssh.PermissionDenied):
            raise RuntimeError('SSH authentication failed. Check the user and key or password.') from None
        if isinstance(exc, FileNotFoundError):
            raise RuntimeError('SSH key file not found. Choose a key file or use a password.') from None
        if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
            raise RuntimeError('SSH connection timed out. Check the host, port and network.') from None
        if isinstance(exc, OSError) and getattr(exc, 'errno', None) in (-2, -3, -5):
            raise RuntimeError('SSH could not find that host. Check the host name.') from None
        raise RuntimeError('SSH connection failed. Check the host, port and network.') from None


async def test_connection(meta):
    conn = None
    try:
        conn = await connect(meta)
        result = await conn.run('python3 --version && whoami', timeout=10)
        if result.exit_status:
            message = (result.stderr or '').strip()
            if 'python3' in message.lower() or result.exit_status == 127:
                raise RuntimeError('Python 3 is not installed on this machine')
            raise RuntimeError('SSH login worked, but the test command failed.')
        return {'ok': True, 'message': result.stdout.strip().replace('\n', ' · '), 'host_fingerprint': meta.get('host_fingerprint')}
    except (RuntimeError, HostChanged) as exc:
        return {'ok': False, 'message': str(exc)}
    except Exception:
        return {'ok': False, 'message': 'SSH test failed. Check the host, port, user and authentication.'}
    finally:
        if conn:
            with suppress(Exception):
                conn.close()


def free_port(output):
    used = set(map(int, re.findall(r':(\d+)\b', output or '')))
    for port in range(18765, 18791):
        if port not in used:
            return port
    raise RuntimeError('No free agent port on the machine. Check ports 18765–18790.')


def agent_matches(result, source):
    words = (result.stdout or '').split()
    return bool(words) and words[0] == hashlib.sha256(source).hexdigest()


async def upload(conn):
    source = AGENT.read_bytes()
    result = await conn.run('mkdir -p ~/.orbit && chmod 700 ~/.orbit && sha256sum ~/.orbit/orbit_agent.py 2>/dev/null || true', timeout=15)
    if not agent_matches(result, source):
        async with conn.start_sftp_client() as sftp:
            await sftp.put(str(AGENT), '.orbit/orbit_agent.py')
        return True
    return False


class SSHLink:
    can_run_desktop = True

    def __init__(self, machine, notify):
        self.machine = machine
        self.meta = machine['meta']
        self.notify = notify
        self.stopping = False
        self.lock = asyncio.Lock()
        self.conn = None
        self.client = None
        self.remote_port = None
        self.token = None

    async def _close_conn(self):
        if self.conn:
            with suppress(Exception):
                self.conn.close()
                await _sleep(0)

    async def _forward(self, remote):
        listener = await self.conn.forward_local_port('127.0.0.1', 0, '127.0.0.1', int(remote))
        return listener.get_port()

    async def _wait_ping(self, client, timeout):
        deadline = _now() + timeout
        while True:
            if await client.ping():
                return True
            if _now() >= deadline:
                return False
            await _sleep(0.5)

    async def _open(self, reuse=False):
        from .tunnel import RemoteClient
        await self.notify('booting', 'Connecting over SSH…')
        self.conn = await connect(self.meta)
        if not reuse:
            await self.notify('booting', 'Checking Python and copying the agent…')
            check = await self.conn.run('python3 --version', timeout=15)
            if check.exit_status:
                raise RuntimeError('Python 3 is not installed on this machine')
            ports = await self.conn.run('ss -ltn', timeout=15)
            self.remote_port = free_port(ports.stdout)
            await upload(self.conn)
            self.token = secrets.token_urlsafe(32)
            cmd = (f'nohup python3 ~/.orbit/orbit_agent.py --port {self.remote_port} --token {self.token} '
                   f'--work-dir ~/orbit/work > ~/.orbit/agent.log 2>&1 </dev/null &')
            await self.conn.run(cmd, timeout=15)
            await self.notify('booting', 'Waiting for the agent… first start can take 20 seconds.')
        self.meta['local_api_port'] = await self._forward(self.remote_port)
        self.client = RemoteClient(self.meta['local_api_port'], self.token, on_disconnect=self.reconnect)
        ok = await self._wait_ping(self.client, 5 if reuse else BOOT_TIMEOUT)
        if not ok:
            await self.client.aclose()
            self.client = None
            raise TimeoutError('Agent did not answer')
        self.meta['local_desktop_port'] = await self._forward(6901)
        return self.client

    async def start(self, resume=False):
        self.stopping = False
        try:
            return await self._open()
        except BaseException:
            await self.disconnect()
            raise

    async def disconnect(self):
        await self._close_conn()
        if self.client:
            with suppress(Exception):
                await self.client.aclose()
        self.meta['local_api_port'] = None
        self.meta['local_desktop_port'] = None
        self.conn = None
        self.client = None

    async def reconnect(self):
        async with self.lock:
            if self.stopping:
                return None
            if self.client and self.conn and not self.conn.is_closed():
                return self.client
            await self.disconnect()
            await self.notify('lost', 'SSH connection lost. Reconnecting…')
            deadline = _now() + 300
            delay = 2
            sleeps = []
            while not self.stopping:
                if _now() >= deadline:
                    break
                await _sleep(delay)
                sleeps.append(delay)
                if self.stopping:
                    return None
                if _now() > deadline + 30:
                    break
                try:
                    if self.token and self.remote_port:
                        try:
                            client = await self._open(reuse=True)
                        except TimeoutError:
                            await self.disconnect()
                            client = await self._open(reuse=False)
                    else:
                        client = await self._open(reuse=False)
                    await self.notify('ready', None)
                    return client
                except HostChanged:
                    await self.disconnect()
                    await self.notify('error', CHANGED)
                    raise
                except asyncio.CancelledError:
                    raise
                except Exception:
                    await self.disconnect()
                    if _now() >= deadline:
                        break
                    delay = min(15, delay * 2)
            if not self.stopping:
                await self.disconnect()
                message = 'Lost connection to the machine'
                await self.notify('error', message)
                raise RuntimeError(message)
            return None

    async def stop(self):
        self.stopping = True
        async with self.lock:
            client = self.client
            if client:
                with suppress(Exception):
                    await client.shutdown()
            await self.disconnect()
            self.token = None
            self.remote_port = None
            await self.notify('stopped', None)

    async def delete(self):
        await self.stop()
