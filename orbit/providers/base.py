"""Provider interface. A provider turns a machine row into a live RemoteClient."""
from abc import ABC, abstractmethod


class Provider(ABC):
    can_run_desktop = False

    def __init__(self, machine, notify):
        self.machine = machine
        self.meta = machine.setdefault('meta', {})
        self.notify = notify
        self.client = None

    @abstractmethod
    async def start(self, resume=False):
        ...

    @abstractmethod
    async def stop(self):
        ...

    @abstractmethod
    async def delete(self):
        ...

    async def reconnect(self):
        return None
