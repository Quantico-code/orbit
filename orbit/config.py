"""Local paths and constants. Orbit binds to loopback only."""
import os
from pathlib import Path

VERSION = '1.0.0'
HOST = '127.0.0.1'
PORT = 8766
ROOT = Path(os.getenv('ORBIT_HOME') or (Path.home() / 'Library/Application Support/Orbit')).expanduser()
LIBRARY = ROOT / 'library'
SNAPSHOTS = ROOT / 'snapshots'
EXPORTS = ROOT / 'exports'
NOTEBOOKS = ROOT / 'notebooks'
LOGS = ROOT / 'logs'
KAGGLE = ROOT / 'kaggle'
SSH = ROOT / 'ssh'
AGENT = Path(__file__).resolve().parents[1] / 'agent/orbit_agent.py'
STATIC = Path(__file__).resolve().parent / 'static'
DB = ROOT / 'orbit.db'


def ensure():
    for folder in (ROOT, LIBRARY, SNAPSHOTS, EXPORTS, NOTEBOOKS, LOGS, SSH, KAGGLE):
        folder.mkdir(parents=True, exist_ok=True)
    try:
        ROOT.chmod(0o700)
    except OSError:
        pass
    key_path, pub_path = SSH / 'orbit_ed25519', SSH / 'orbit_ed25519.pub'
    if not key_path.exists():
        import asyncssh
        key = asyncssh.generate_private_key('ssh-ed25519')
        key.write_private_key(str(key_path))
        key_path.chmod(0o600)
        pub_path.write_text(key.export_public_key().decode())
        pub_path.chmod(0o644)


def public_key():
    path = SSH / 'orbit_ed25519.pub'
    return path.read_text().strip() if path.exists() else ''
