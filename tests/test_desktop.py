"""Desktop install/start command builders and URL builder. No apt, no display."""
import sys
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'agent'))
import orbit_agent as agent  # noqa: E402
from orbit import machines  # noqa: E402


def test_apt_package_list_and_sudo_prefix(tmp_path):
    script = agent.desktop_install_script(root=False, work_dir=tmp_path / 'work', home_dir=tmp_path / 'home', password='abcd1234')
    packages = ['xfce4', 'xfce4-terminal', 'xfce4-goodies', 'dbus-x11', 'tigervnc-standalone-server', 'novnc', 'websockify', 'xclip', 'xdotool', 'mesa-utils', 'libgl1-mesa-dri']
    assert 'sudo apt-get update -qq' in script
    assert 'sudo apt-get install -y -qq -o Dpkg::Options::=--force-confold ' + ' '.join(packages) in script
    # Compiled xstartup command is exact.
    fake = []
    def run_cmd(cmd):
        fake.append(cmd)
        return ''
    run_cmd(script)
    assert fake and fake[0].startswith('set -e\nif ! sudo -n true 2>/dev/null; then')
    assert 'Orbit needs root or passwordless sudo to install the desktop.' in script
    assert '\nsudo apt-get update -qq\n' in script
    root_script = agent.desktop_install_script(root=True, work_dir=tmp_path / 'work', home_dir=tmp_path / 'home', password='abcd1234')
    assert 'sudo ' not in root_script
    assert 'passwordless sudo' not in root_script
    assert root_script.startswith('set -e\napt-get update -qq')


def test_xstartup_loads_orbit_env_password_file_and_symlink(tmp_path):
    home = tmp_path / 'home'
    work = tmp_path / 'work'
    script = agent.desktop_install_script(root=True, work_dir=work, home_dir=home, password='abcd1234')
    assert '[ -f "$HOME/.orbit/env" ] && . "$HOME/.orbit/env"' in script
    assert 'exec startxfce4' in script
    assert "unset SESSION_MANAGER" in script and "unset DBUS_SESSION_BUS_ADDRESS" in script
    assert "printf '%s\\n' abcd1234 | vncpasswd -f >" in script
    assert ".vnc/passwd" in script and 'chmod 600' in script
    assert 'xfce4-terminal' in script and 'xfce4-panel.xml' in script
    assert 'ln -sfn' in script and 'Desktop/Inputs' in script
    assert 'setxkbmap gb' in script


def test_geometry_validation_and_start_commands(tmp_path):
    assert agent.validate_geometry('1600x900') == '1600x900'
    for geometry in ('1280x720', '1600x900', '1920x1080'):
        cmds = agent.desktop_start_commands(geometry, home_dir=tmp_path / 'home')
        assert cmds[0][0] == 'Xtigervnc'
        assert ':1' in cmds[0] and '-geometry' in cmds[0] and geometry in cmds[0]
        assert '-localhost' in cmds[0] and 'yes' in cmds[0]
        assert '-rfbauth' in cmds[0] and str(tmp_path / 'home/.vnc/passwd') in cmds[0]
        assert '-SecurityTypes' in cmds[0] and 'VncAuth' in cmds[0]
        assert cmds[1] == ['websockify', '--web', '/usr/share/novnc', '127.0.0.1:6901', '127.0.0.1:5901']
    for bad in ('800x600', '1600x900; rm -rf /', '', '1920X1080'):
        with pytest.raises(ValueError):
            agent.validate_geometry(bad)


def test_view_url_builder_has_autoconnect_resize_password():
    url = machines.desktop_view_url(43210, 'abcd1234')
    assert url.startswith('http://127.0.0.1:43210/vnc.html?')
    assert 'autoconnect=true' in url and 'resize=scale' in url and 'password=abcd1234' in url
    url2 = agent.desktop_view_url(43210, 'abcd1234')
    assert url == url2
    # Special characters are URL-encoded by the app builder.
    encoded = machines.desktop_view_url(1234, 'a&b c')
    assert 'password=a%26b%20c' in encoded


def test_desktop_state_calls_and_shortcut(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    (home / '.vnc').mkdir(parents=True)
    (home / '.vnc' / 'passwd').write_text('stub')
    (home / '.vnc' / 'xstartup').write_text('#!/bin/sh\n')
    monkeypatch.setattr(agent, 'HOME', home)
    monkeypatch.setattr(agent, 'PASSWORD', 'abcd1234')
    monkeypatch.setattr(agent, 'GEOMETRY', '1600x900')
    monkeypatch.setattr(agent, 'GUI', [])
    monkeypatch.setattr(agent, 'desktop_installed', lambda: True)
    monkeypatch.setattr(agent, 'desktop_running', lambda: True)
    assert agent.desktop_installed() and agent.desktop_running()
    result = __import__('asyncio').run(agent.start_desktop('1280x720', reuse=True))
    # An already running desktop is reused with its existing geometry.
    assert result['running'] is True and result['geometry'] == '1600x900'
    # Shortcut runs through bash -lc so it sees secrets.
    path = agent.shortcut('My App', 'echo hi', 'utilities-terminal')
    text = path.read_text()
    assert 'Exec=bash -lc' in text and 'My App' in text
    assert path == tmp_path / 'home' / 'Desktop' / 'My-App.desktop'


def test_vnc_password_persists_for_reconnect(tmp_path, monkeypatch):
    state = tmp_path / 'state'
    monkeypatch.setattr(agent, 'STATE', state, raising=False)
    monkeypatch.setattr(agent, 'PASSWORD', 'abcd1234')
    agent.save_vnc_password()
    saved = state / 'vnc_password'
    assert saved.read_text() == 'abcd1234'
    assert saved.stat().st_mode & 0o777 == 0o600
    monkeypatch.setattr(agent, 'PASSWORD', '')
    agent.load_vnc_password(state)
    assert agent.PASSWORD == 'abcd1234'


def test_stale_desktop_process_matcher(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    monkeypatch.setattr(agent, 'HOME', home)
    passwd = str(home / '.vnc/passwd')
    assert agent._is_stale_desktop(['Xtigervnc', ':1', '-rfbauth', passwd])
    assert not agent._is_stale_desktop(['Xtigervnc', ':2', '-rfbauth', passwd])
    assert agent._is_stale_desktop(['websockify', '--web', '/usr/share/novnc', '127.0.0.1:6901', '127.0.0.1:5901'])
    assert not agent._is_stale_desktop(['python3', 'server.py'])
