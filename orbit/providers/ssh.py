"""SSH machines share all connection steps with RunPod through SSHLink."""
from ..ssh_link import SSHLink, test_connection, CHANGED


class SSHProvider(SSHLink):
    """A Linux machine the user controls. Orbit reaches it through SSH only."""
    can_run_desktop = True


__all__ = ['SSHProvider', 'test_connection', 'CHANGED']
