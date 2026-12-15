"""Demo machine: the agent runs as a local loopback subprocess. No desktop."""
import asyncio
import contextlib
import os
import subprocess
import sys
from .. import config
from ..tunnel import RemoteClient
from .base import Provider


class DemoProvider(Provider):
    can_run_desktop = False

    def __init__(self, machine, notify):
        super().__init__(machine, notify)
        self.process = None
        self.port = 18765
        self.token = 'demo'

    @property
    def work_dir(self):
        return config.ROOT / 'demo-work'

    async def start(self, resume=False):
        self.work_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, ORBIT_DEMO='1', ORBIT_STATE_DIR=str(config.ROOT / 'demo-state'))
        await self.notify('booting', 'Starting the demo machine on this laptop…')
        self.process = subprocess.Popen(
            [sys.executable, str(config.AGENT), '--port', str(self.port), '--token', self.token, '--work-dir', str(self.work_dir)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, start_new_session=True)
        config.LOGS.mkdir(parents=True, exist_ok=True)
        self.client = RemoteClient(self.port, self.token)
        for _ in range(80):
            if self.process.poll() is not None:
                raise RuntimeError('The demo agent did not start. Check that port 18765 is free.')
            if await self.client.ping():
                self.meta['local_api_port'] = self.port
                self.meta['work_dir'] = str(self.work_dir)
                return self.client
            await asyncio.sleep(0.25)
        await self.release()
        raise RuntimeError('The demo agent did not answer in time.')

    async def release(self):
        proc = self.process
        self.process = None
        if self.client:
            with contextlib.suppress(Exception):
                await self.client.shutdown()
            await self.client.aclose()
            self.client = None
        if proc and proc.poll() is None:
            for _ in range(20):
                if proc.poll() is not None:
                    break
                await asyncio.sleep(0.1)
            if proc.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, 15)
                await asyncio.sleep(0.2)
            if proc.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, 9)
        self.meta['local_api_port'] = None

    async def stop(self):
        await self.release()
        await self.notify('stopped', None)

    async def delete(self):
        await self.stop()
