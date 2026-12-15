"""Async HTTP client for one agent, reached on a local SSH forward."""
import asyncio
import contextlib
import httpx


class AgentError(RuntimeError):
    pass


def _detail(resp):
    try:
        data = resp.json()
        detail = data.get('error') or data.get('detail') or data.get('text')
    except Exception:
        detail = None
    return detail or ('Agent request failed (HTTP %s).' % resp.status_code)


class RemoteClient:
    def __init__(self, port, token, on_disconnect=None, host='127.0.0.1', timeout=10.0):
        self.port = int(port)
        self.token = token
        self.on_disconnect = on_disconnect
        self._lost = False
        self.http = httpx.AsyncClient(base_url=f'http://{host}:{self.port}',
                                      headers={'X-Orbit-Token': token}, timeout=httpx.Timeout(timeout, connect=5.0),
                                      trust_env=False)

    def _lost_now(self):
        if not self._lost and self.on_disconnect:
            self._lost = True
            try:
                res = self.on_disconnect()
                if asyncio.iscoroutine(res):
                    asyncio.create_task(res)
            except Exception:
                pass

    async def _req(self, method, path, timeout=None, **kw):
        try:
            resp = await self.http.request(method, path, timeout=timeout, **kw)
        except httpx.TransportError:
            self._lost_now()
            raise AgentError('The machine did not answer. Reconnecting…') from None
        except httpx.HTTPError:
            raise AgentError('Agent request failed.') from None
        if resp.status_code == 401:
            raise AgentError('The agent did not accept this session. Restart the machine.')
        if resp.status_code >= 400:
            raise AgentError(_detail(resp))
        if resp.headers.get('content-type', '').startswith('application/json'):
            return resp.json()
        return resp

    async def ping(self):
        try:
            resp = await self.http.get('/api/ping', timeout=3)
            return resp.status_code == 200 and bool(resp.json().get('ok'))
        except Exception:
            return False

    async def sys(self): return await self._req('GET', '/api/sys')
    async def exec(self, cmd, cwd=None, timeout_s=120, use_secrets=True):
        return await self._req('POST', '/api/exec', json=dict(cmd=cmd, cwd=cwd, timeout_s=timeout_s, use_secrets=use_secrets), timeout=timeout_s + 10)
    async def start_job(self, cmd, cwd=None, timeout_s=600, use_secrets=True):
        return await self._req('POST', '/api/jobs', json=dict(cmd=cmd, cwd=cwd, timeout_s=timeout_s, use_secrets=use_secrets), timeout=30)
    async def job(self, job_id): return await self._req('GET', f'/api/jobs/{job_id}')
    async def job_stop(self, job_id): return await self._req('POST', f'/api/jobs/{job_id}/stop')
    async def files(self, path='.'): return await self._req('GET', '/api/files', params={'path': path})
    async def read_file(self, path): return await self._req('GET', '/api/file', params={'path': path})
    async def download_file(self, path):
        resp = await self._req('GET', '/api/file', params={'path': path, 'raw': 1}, timeout=60)
        return resp.content
    async def write_file(self, path, content, mode='raw'):
        if mode == 'json':
            return await self._req('PUT', '/api/file', params={'path': path}, json={'content': content}, timeout=30)
        data = content.encode() if isinstance(content, str) else content
        return await self._req('PUT', '/api/file', params={'path': path}, content=data, headers={'Content-Type': 'application/octet-stream'}, timeout=60)
    async def upload(self, path, filename, data):
        return await self._req('POST', '/api/upload', params={'path': path}, files={'file': (filename, data)}, timeout=60)
    async def delete(self, path): return await self._req('DELETE', '/api/file', params={'path': path})
    async def mkdir(self, path): return await self._req('POST', '/api/mkdir', json={'path': path})
    async def rename(self, src, dst): return await self._req('POST', '/api/rename', json={'from': src, 'to': dst})
    async def pip(self, packages): return await self._req('POST', '/api/pip', json={'packages': packages}, timeout=30)
    async def procs(self): return await self._req('GET', '/api/procs')
    async def kill(self, pid): return await self._req('POST', '/api/kill', json={'pid': pid})
    async def shutdown(self): return await self._req('POST', '/api/shutdown', timeout=10)
    async def push_secrets(self, env): return await self._req('POST', '/api/secrets', json={'env': env})
    async def inputs_manifest(self): return await self._req('GET', '/api/inputs/manifest', timeout=60)
    async def inputs_upload_file(self, dest, relpath, path):
        with open(path, 'rb') as f:
            return await self._req('POST', '/api/inputs/file', params={'dest': dest, 'path': relpath}, files={'file': (path.name, f)}, timeout=30)
    async def inputs_folder(self, dest): return await self._req('POST', '/api/inputs/folder', json={'dest': dest})
    async def inputs_cleanup(self, keep): return await self._req('POST', '/api/inputs/cleanup', json={'keep': keep}, timeout=60)
    async def inputs_list(self): return await self._req('GET', '/api/inputs')
    async def desktop(self): return await self._req('GET', '/api/desktop')
    async def desktop_install(self): return await self._req('POST', '/api/desktop/install', timeout=30)
    async def desktop_start(self, geometry='1600x900', reuse=False): return await self._req('POST', '/api/desktop/start', json={'geometry': geometry, 'reuse': reuse}, timeout=30)
    async def desktop_stop(self): return await self._req('POST', '/api/desktop/stop')
    async def desktop_clipboard_get(self): return await self._req('GET', '/api/desktop/clipboard')
    async def desktop_clipboard_set(self, text): return await self._req('POST', '/api/desktop/clipboard', json={'text': text})
    async def desktop_launch(self, cmd): return await self._req('POST', '/api/desktop/launch', json={'cmd': cmd})
    async def desktop_shortcut(self, name, exec_cmd, icon=None): return await self._req('POST', '/api/desktop/shortcut', json={'name': name, 'exec': exec_cmd, 'icon': icon})
    async def apps(self): return await self._req('GET', '/api/apps')
    async def app_install(self, app_id): return await self._req('POST', f'/api/apps/{app_id}/install', timeout=30)
    async def script_save(self, name, code): return await self._req('POST', '/api/scripts/save', json={'name': name, 'code': code})
    async def script_run(self, name, args=''): return await self._req('POST', '/api/scripts/run', json={'name': name, 'args': args}, timeout=30)
    async def script_list(self): return await self._req('GET', '/api/scripts')
    async def script_delete(self, name): return await self._req('DELETE', '/api/scripts', params={'name': name})
    async def snapshot_make(self, name): return await self._req('POST', '/api/snapshot', json={'name': name}, timeout=120)
    async def snapshot_download(self, name):
        resp = await self._req('GET', '/api/snapshot/download', params={'name': name}, timeout=60)
        return resp.content
    async def snapshot_restore(self, content):
        return await self._req('POST', '/api/snapshot/restore', content=content, headers={'Content-Type': 'application/gzip'}, timeout=180)

    @property
    def ws_url(self):
        return f'ws://127.0.0.1:{self.port}/api/ws/term'

    async def aclose(self):
        with contextlib.suppress(Exception):
            await self.http.aclose()
