import asyncio
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def orbit_home(tmp_path, monkeypatch):
    """Isolated app data for backend tests. Import modules after env is set."""
    home = tmp_path / 'orbit-home'
    home.mkdir()
    monkeypatch.setenv('ORBIT_HOME', str(home))
    monkeypatch.setenv('ORBIT_NO_KEYRING', '1')
    from orbit import config, db
    monkeypatch.setattr(config, 'ROOT', home)
    monkeypatch.setattr(config, 'LIBRARY', home / 'library')
    monkeypatch.setattr(config, 'SNAPSHOTS', home / 'snapshots')
    monkeypatch.setattr(config, 'EXPORTS', home / 'exports')
    monkeypatch.setattr(config, 'NOTEBOOKS', home / 'notebooks')
    monkeypatch.setattr(config, 'LOGS', home / 'logs')
    monkeypatch.setattr(config, 'SSH', home / 'ssh')
    monkeypatch.setattr(config, 'KAGGLE', home / 'kaggle')
    monkeypatch.setattr(config, 'DB', home / 'orbit.db')
    # keyring cache is keyed by root, so a new root gets a new key.
    return home


@pytest.fixture
def db_ready(orbit_home):
    from orbit import db
    asyncio.run(db.init_db())
    return orbit_home
