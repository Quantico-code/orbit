"""RunPod GPU pods through the official REST API, then the shared SSH link."""
import asyncio
import re
import time
import httpx
from ..ssh_link import SSHLink, HostChanged, CHANGED
from .base import Provider

BASE = 'https://rest.runpod.io/v1/'
IMAGE = 'runpod/pytorch:2.4.0-py3.11-cuda12.1.1-devel-ubuntu22.04'
POLL_INTERVAL = 4
BOOT_TIMEOUT = 480
TRANSPORT = None

# Labels match the short names in the UI. Requests use RunPod's real GPU type ids.
GPU_CHOICES = [
    ('RTX 4090', 'NVIDIA GeForce RTX 4090', 0.34),
    ('RTX A5000', 'NVIDIA RTX A5000', 0.16),
    ('L4', 'NVIDIA L4', 0.20),
    ('A40', 'NVIDIA A40', 0.20),
    ('L40S', 'NVIDIA L40S', 0.44),
    ('A100 80GB PCIe', 'NVIDIA A100 80GB PCIe', 1.19),
]
ALIASES = {label: gid for label, gid, _ in GPU_CHOICES} | {gid: gid for _, gid, _ in GPU_CHOICES}
FALLBACK_PRICES = {gid: price for _, gid, price in GPU_CHOICES}
_sleep = asyncio.sleep
_now = time.monotonic


class RunPodError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


async def _api(method, path, api_key, body=None, timeout=30):
    headers = {'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'}
    try:
        async with httpx.AsyncClient(base_url=BASE, headers=headers, timeout=timeout, transport=TRANSPORT) as client:
            resp = await client.request(method, path, json=body)
    except httpx.TimeoutException:
        raise RunPodError('RunPod did not answer in time. Check your network connection.') from None
    except httpx.HTTPError:
        raise RunPodError('Could not reach RunPod. Check your network connection.') from None
    if resp.status_code >= 400:
        code = resp.status_code
        detail = ''
        try:
            data = resp.json()
            detail = str(data.get('error') or data.get('message') or '')
            if isinstance(data.get('error'), dict):
                detail = str(data['error'].get('message') or '')
        except Exception:
            pass
        detail = re.sub(r'(?i)bearer\s+\S+', 'Bearer ••••', detail)[:180]
        if code == 401:
            msg = 'RunPod rejected the API key (HTTP 401). Check the key.'
        elif code == 403:
            msg = 'RunPod refused this request (HTTP 403). Check the key permissions.'
        elif code == 429:
            msg = 'RunPod is rate limiting requests (HTTP 429). Wait a moment and try again.'
        else:
            msg = f'RunPod returned HTTP {code}.' + (f' {detail}' if detail else '')
        raise RunPodError(msg, code)
    if resp.status_code == 204 or not resp.content:
        return {}
    try:
        return resp.json()
    except Exception:
        return {}


async def check(api_key):
    if not api_key:
        return {'status': 'error', 'error': 'Enter a RunPod API key.', 'http_status': None}
    try:
        await _api('GET', 'pods?limit=1', api_key)
        return {'status': 'ready', 'http_status': 200}
    except RunPodError as exc:
        return {'status': 'error', 'error': str(exc), 'http_status': exc.status}


def _price(item):
    prices = []
    for key in ('securePrice', 'communityPrice', 'minimumPodPrice', 'pricePerHour', 'hourlyPrice', 'price'):
        value = item.get(key)
        if isinstance(value, (int, float)) and value > 0:
            prices.append(float(value))
    return round(min(prices), 2) if prices else None


def _unwrap(doc):
    if isinstance(doc, dict):
        for key in ('data', 'pod', 'gpu'):
            if isinstance(doc.get(key), dict) and key in doc and len(doc) <= 4:
                return doc[key]
    return doc if isinstance(doc, dict) else {}


async def list_gpus(api_key=None):
    """Return the built-in GPU list with live prices when available, else labelled fallbacks."""
    live = {}
    error = None
    if api_key:
        try:
            doc = await _api('GET', 'gpus', api_key)
            raw = doc if isinstance(doc, list) else (doc.get('gpus') or doc.get('data') or doc.get('gpuTypes') or [])
            if isinstance(raw, dict):
                raw = list(raw.values())
            for item in raw:
                if not isinstance(item, dict):
                    continue
                iid = str(item.get('id') or item.get('gpuTypeId') or '')
                display = str(item.get('displayName') or item.get('name') or '')
                if iid:
                    live[iid] = item
                    if display:
                        live.setdefault(display, item)
        except RunPodError as exc:
            error = str(exc)
    rows = []
    for label, gid, fallback in GPU_CHOICES:
        item = live.get(gid) or live.get(label)
        if item is None:
            for key, candidate in live.items():
                norm = re.sub(r'[^a-z0-9]', '', key.lower()).replace('nvidia', '').replace('geforce', '')
                wanted = re.sub(r'[^a-z0-9]', '', gid.lower()).replace('nvidia', '').replace('geforce', '')
                if norm == wanted:
                    item = candidate
                    break
        price = _price(item) if item else None
        rows.append({'id': gid, 'name': label, 'price': price or fallback, 'live': price is not None})
    any_price = min(r['price'] for r in rows)
    return {'gpus': rows, 'any_price': any_price, 'live': bool(api_key) and not bool(error) and any(r['live'] for r in rows), 'error': error}


def resolve_gpu_id(gpu_id):
    if not gpu_id or str(gpu_id).lower() in ('any', 'any available'):
        return None
    return ALIASES.get(gpu_id, gpu_id)


def create_payload(name, gpu_id, disk_gb, public_key):
    body = {
        'name': f'orbit-{str(name).strip()}',
        'imageName': IMAGE,
        'gpuCount': 1,
        'containerDiskInGb': int(disk_gb),
        'volumeInGb': 0,
        'ports': ['22/tcp'],
        'env': {'PUBLIC_KEY': public_key},
    }
    resolved = resolve_gpu_id(gpu_id)
    if resolved:
        body['gpuTypeIds'] = [resolved]
    return body


async def create_pod(api_key, name, gpu_id, disk_gb, public_key):
    doc = await _api('POST', 'pods', api_key, body=create_payload(name, gpu_id, disk_gb, public_key))
    pod = _unwrap(doc)
    pod_id = pod.get('id')
    if not pod_id:
        raise RunPodError('RunPod did not return a pod id. Check the RunPod console.')
    return pod


async def delete_pod(api_key, pod_id):
    await _api('DELETE', f'pods/{pod_id}', api_key, timeout=30)


def _port(ports):
    for key in ('22', '22/tcp'):
        if key in ports:
            value = ports[key]
            if isinstance(value, (int, float)):
                return int(value)
            match = re.search(r'\d+', str(value))
            if match:
                return int(match.group())
    return None


def pod_network(doc):
    pod = _unwrap(doc)
    host = pod.get('publicIp')
    ports = pod.get('portMappings') or {}
    port = _port(ports) if isinstance(ports, dict) else None
    runtime = pod.get('runtime') if isinstance(pod.get('runtime'), dict) else {}
    if not host and isinstance(runtime.get('ports'), list):
        for p in runtime['ports']:
            if isinstance(p, dict) and str(p.get('private')) in ('22', '22/tcp'):
                host, port = p.get('ip'), p.get('public')
    status = str(pod.get('status') or pod.get('desiredStatus') or '').upper()
    return host, port, status, pod


class RunPodProvider(SSHLink):
    can_run_desktop = True

    def __init__(self, machine, notify, api_key, public_key):
        super().__init__(machine, notify)
        self.api_key = api_key
        self.public_key = public_key
        self.machine['provider_ref'] = self.meta.get('pod_id') or self.machine.get('provider_ref')

    @property
    def pod_id(self):
        return self.machine.get('provider_ref') or self.meta.get('pod_id')

    async def _poll_pod(self):
        ref = self.pod_id
        deadline = _now() + BOOT_TIMEOUT
        last = None
        while True:
            try:
                doc = await _api('GET', f'pods/{ref}', self.api_key, timeout=20)
            except RunPodError as exc:
                raise RuntimeError(f'Pod {ref} status check failed: {exc} The pod may still be billing. Delete the pod to stop charges.') from None
            host, port, status, pod = pod_network(doc)
            if status in ('EXITED', 'TERMINATED', 'DEAD', 'STOPPED') and not host:
                raise RuntimeError(f'Pod {ref} stopped before it was ready. Start it again or delete the pod.')
            if status in ('FAILED', 'ERROR') or pod.get('error'):
                raise RuntimeError(f'Pod {ref} could not start. Delete the pod to stop charges.')
            if host and port and status not in ('EXITED', 'TERMINATED', 'STOPPED'):
                self.meta['ssh_host'] = str(host)
                self.meta['ssh_port'] = int(port)
                self.meta['ssh_user'] = 'root'
                await self.notify('booting', 'Waiting for SSH…')
                return
            text = 'Container starting…'
            if _now() >= deadline:
                raise RuntimeError(f'Pod {ref} did not become ready within 8 minutes. It may still be billing. Delete the pod to stop charges.')
            if text != last:
                await self.notify('booting', text)
                last = text
            await _sleep(POLL_INTERVAL)

    async def start(self, resume=False):
        ref = self.pod_id
        self.stopping = False
        if not ref:
            raise RuntimeError('RunPod machine has no pod id. Delete it and create it again.')
        self.meta.setdefault('key_file', str(self.meta.get('key_file') or ''))
        try:
            if resume:
                await self.notify('booting', 'Starting the stopped pod…')
                await _api('POST', f'pods/{ref}/start', self.api_key)
            await self._poll_pod()
            return await self._open()
        except HostChanged:
            await self.disconnect()
            await self.notify('error', CHANGED)
            raise
        except RuntimeError as exc:
            await self.disconnect()
            text = str(exc)
            if ref not in text:
                text = f'Pod {ref}: {text}'
            if 'billing' not in text and 'charges' not in text:
                text += ' Delete the pod if it is still running so you stop paying.'
            await self.notify('error', text)
            raise RuntimeError(text) from None
        except BaseException:
            await self.disconnect()
            raise

    async def stop(self):
        self.stopping = True
        ref = self.pod_id
        async with self.lock:
            try:
                if ref:
                    await _api('POST', f'pods/{ref}/stop', self.api_key, timeout=30)
            except RunPodError as exc:
                await self.notify('error', f'Pod {ref} did not stop: {exc} It may still be billing. Try Stop again or delete the pod.')
                raise RuntimeError(str(exc)) from None
            await self.disconnect()
            self.token = None
            self.remote_port = None
            await self.notify('stopped', None)

    async def delete(self):
        self.stopping = True
        ref = self.pod_id
        await self.disconnect()
        if ref:
            try:
                await delete_pod(self.api_key, ref)
            except RunPodError as exc:
                if exc.status != 404:
                    raise RuntimeError(f'RunPod did not delete pod {ref}: {exc}') from None
        self.token = None
        self.remote_port = None
