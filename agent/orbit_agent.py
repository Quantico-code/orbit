#!/usr/bin/env python3
"""Orbit's standalone loopback worker. One file, no local imports."""
import argparse, asyncio as aio, hashlib, importlib.util, io, json, os, platform, re, secrets, shlex
import shutil, signal, socket, subprocess, sys, tarfile, tempfile, time
from collections import deque
from pathlib import Path

if __name__ == '__main__':
    missing = [p for p in ('aiohttp', 'psutil', 'ptyprocess', 'requests') if importlib.util.find_spec(p) is None]
    if missing:
        venv_dir = Path(os.getenv('ORBIT_STATE_DIR') or (Path.home() / '.orbit')) / 'venv'
        venv_py = venv_dir / 'bin' / 'python'
        try:
            if Path(sys.prefix).resolve() != venv_dir.resolve():
                if not venv_py.exists():
                    subprocess.check_call([sys.executable, '-m', 'venv', str(venv_dir)])
                os.execv(str(venv_py), [str(venv_py), str(Path(__file__).resolve()), *sys.argv[1:]])
            subprocess.check_call([str(venv_py), '-m', 'pip', 'install', '-q', '--disable-pip-version-check', *missing])
        except Exception as exc:
            print('Orbit could not start its private Python environment. Install python3-venv and pip on the machine '
                  '(on Ubuntu/Debian: sudo apt install python3 python3-venv), then try again. ' + str(exc), file=sys.stderr, flush=True)
            raise SystemExit(1)
import psutil, ptyprocess
from aiohttp import web

HOME = Path.home()
DEMO = os.getenv('ORBIT_DEMO') == '1'
GEOMETRIES = ('1280x720', '1600x900', '1920x1080')
JOBS, ENV, GUI = {}, {}, []
APPLIED_KEYS = set()
PASSWORD, GEOMETRY = '', '1600x900'
reply = web.json_response


def check(ok, message='Invalid request.'):
    if not ok:
        raise web.HTTPBadRequest(text=message)


def within(p, base):
    return p == base or base in p.parents


def name(s):
    check(isinstance(s, str) and s not in ('.', '..') and re.fullmatch(r'[A-Za-z0-9_.-]+', s), 'Invalid name.')
    return s


def redact(text):
    values = {v for v in [TOKEN, PASSWORD, *ENV.values()] if isinstance(v, str) and len(v) >= 4}
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, '••••')
    return text


def ensure_symlink():
    desktop = HOME / 'Desktop'
    desktop.mkdir(parents=True, exist_ok=True)
    link = desktop / 'Inputs'
    if link.is_symlink():
        if link.resolve() == INPUTS.resolve():
            return
        link.unlink()
    elif link.exists():
        return
    link.symlink_to(INPUTS)


def safe(path, write=False):
    raw = str(path or '')
    p = (WORK / Path(raw).expanduser()).resolve() if not Path(raw).expanduser().is_absolute() else Path(raw).expanduser().resolve()
    if within(p, STATE) or within(p, HOME / '.vnc') or (DEMO and not within(p, WORK)):
        raise web.HTTPForbidden(text='Protected path.')
    if write and (p == Path('/') or within(p, INPUTS) or any(within(p, Path('/' + x)) for x in 'etc usr bin sbin boot dev proc sys'.split())):
        raise web.HTTPForbidden(text='Protected path.')
    return p


def child(base, s):
    check(isinstance(s, str) and s and not Path(s).is_absolute() and '..' not in Path(s).parts and '\x00' not in s)
    p = (base / s).resolve()
    check(within(p, base) and p != base, 'Invalid path.')
    return p


def private_write(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load_vnc_password(state):
    global PASSWORD
    path = Path(state) / 'vnc_password'
    if path.exists():
        try:
            value = path.read_text().strip()
            if re.fullmatch(r'[A-Za-z0-9_-]{4,64}', value):
                PASSWORD = value
            path.chmod(0o600)
        except OSError:
            pass


def save_vnc_password():
    private_write(STATE / 'vnc_password', PASSWORD, 0o600)


def write_vnc_passwd():
    """Generate or persist the desktop password and write the VNC auth file from it."""
    global PASSWORD
    PASSWORD = PASSWORD or secrets.token_hex(4)
    save_vnc_password()
    try:
        result = subprocess.run(['vncpasswd', '-f'], input=PASSWORD.encode(), capture_output=True, timeout=10, check=True)
    except Exception:
        raise web.HTTPInternalServerError(text='Could not write the VNC password file. Reinstall the desktop or check that vncpasswd is installed.') from None
    private_write(HOME / '.vnc/passwd', result.stdout, 0o600)


def env(use=True):
    base = dict(os.environ, DEBIAN_FRONTEND='noninteractive', TERM='xterm-256color')
    if use:
        base.update(ENV)
    else:
        for k in APPLIED_KEYS:
            base.pop(k, None)
    return base


def kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


async def execute(data, job=None):
    started = time.monotonic()
    cmd = data.get('cmd', '')
    if not isinstance(cmd, str) or not cmd.strip():
        return dict(stdout='', stderr='No command.', exit_code=2, duration_s=0.0)
    cwd = safe(data.get('cwd') or '.')
    if not cwd.is_dir():
        return dict(stdout='', stderr='Working folder not found.', exit_code=2, duration_s=0.0)
    timeout = max(1.0, min(600.0, float(data.get('timeout_s', 120))))
    proc = await aio.create_subprocess_exec('/bin/bash', '-lc', cmd, cwd=cwd, env=env(data.get('use_secrets', True)),
                                            stdin=subprocess.DEVNULL, stdout=aio.subprocess.PIPE, stderr=aio.subprocess.PIPE, start_new_session=True)
    if job is not None:
        job['_proc'] = proc
    out, err = [], []
    async def pump(stream, target):
        while True:
            line = await stream.readline()
            if not line:
                break
            text = redact(line.decode(errors='replace'))
            if job is not None:
                for piece in text.splitlines() or ['']:
                    if len(job['output']) < 500:
                        job['output'].append(piece)
            else:
                target.append(text)
    tasks = [aio.create_task(pump(proc.stdout, out)), aio.create_task(pump(proc.stderr, err))]
    code = 124
    try:
        await aio.wait_for(aio.gather(*tasks, proc.wait()), timeout)
        code = proc.returncode
    except aio.TimeoutError:
        err.append('Timed out.\n')
        kill_group(proc)
        await proc.wait()
        for task in tasks:
            task.cancel()
    except aio.CancelledError:
        kill_group(proc)
        await proc.wait()
        raise
    finally:
        if proc.returncode is None:
            kill_group(proc)
            await proc.wait()
    return dict(stdout=''.join(out), stderr=''.join(err), exit_code=code, duration_s=round(time.monotonic() - started, 3))


def job(data, after=None, marker=None):
    jid = secrets.token_hex(12)
    item = dict(id=jid, running=True, created_at=time.time(), output=deque(maxlen=500), exit_code=None, _proc=None)
    JOBS[jid] = item
    async def run():
        try:
            payload = dict(data)
            payload.setdefault('timeout_s', 600)
            result = await execute(payload, item)
            item['exit_code'] = result['exit_code']
            if result['exit_code'] == 0:
                if after:
                    try:
                        await after()
                    except Exception as exc:
                        item['output'].append('Post-install step failed: ' + redact(str(exc)))
                        item['exit_code'] = 1
                if item['exit_code'] == 0 and marker:
                    item['output'].append('APP_INSTALLED ' + marker)
        except aio.CancelledError:
            item['exit_code'] = -9
        except Exception as exc:
            item['exit_code'] = 1
            item['output'].append('Job failed: ' + redact(str(exc)))
        finally:
            item['running'] = False
            item['_proc'] = None
    item['_task'] = aio.create_task(run())
    return reply({'job_id': jid})


# Desktop command builders are pure so tests can check the exact Linux commands.
def validate_geometry(geometry):
    if geometry not in GEOMETRIES:
        raise ValueError('Unsupported desktop resolution.')
    return geometry


def sudo_precheck(prefix, what):
    if not prefix:
        return ''
    return (
        "if ! sudo -n true 2>/dev/null; then\n"
        f"  echo {shlex.quote(f'Orbit needs root or passwordless sudo to install {what}. Configure passwordless sudo for this user (or connect as root), then try again.')} >&2\n"
        "  exit 1\n"
        "fi\n"
    )


def desktop_install_script(root=False, work_dir=None, home_dir=None, password=None):
    prefix = '' if root else 'sudo '
    escape = shlex.quote
    return f"""set -e
{sudo_precheck(prefix, 'the desktop')}{prefix}apt-get update -qq
{prefix}apt-get install -y -qq -o Dpkg::Options::=--force-confold xfce4 xfce4-terminal xfce4-goodies dbus-x11 tigervnc-standalone-server novnc websockify xclip xdotool mesa-utils libgl1-mesa-dri
mkdir -p {escape(str(home_dir or HOME / '.vnc'))} {escape(str(home_dir or HOME / '.config/xfce4/xfconf/xfce-perchannel-xml'))} {escape(str(home_dir or HOME / 'Desktop'))}
printf '%s\\n' {escape(password or PASSWORD)} | vncpasswd -f > {escape(str((home_dir or HOME) / '.vnc/passwd'))}
chmod 600 {escape(str((home_dir or HOME) / '.vnc/passwd'))}
cat > {escape(str((home_dir or HOME) / '.vnc/xstartup'))} <<'ORBIT_XSTARTUP'
#!/bin/sh
unset SESSION_MANAGER
unset DBUS_SESSION_BUS_ADDRESS
[ -f "$HOME/.orbit/env" ] && . "$HOME/.orbit/env"
setxkbmap gb 2>/dev/null || true
exec startxfce4
ORBIT_XSTARTUP
chmod +x {escape(str((home_dir or HOME) / '.vnc/xstartup'))}
cat > {escape(str((home_dir or HOME) / '.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-keyboard-shortcuts.xml'))} <<'ORBIT_KEYS'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfce4-keyboard-shortcuts" version="1.0"><property name="custom" type="empty"><property name="override" type="bool" value="true"/><property name="/commands/custom/&lt;Primary&gt;&lt;Alt&gt;t" type="string" value="xfce4-terminal"/></property></channel>
ORBIT_KEYS
cat > {escape(str((home_dir or HOME) / '.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-panel.xml'))} <<'ORBIT_PANEL'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfce4-panel" version="1.0"><property name="panels" type="array"><value type="int" value="1"/><property name="panel-1" type="empty"><property name="position" type="string" value="p=6;x=0;y=0"/><property name="length" type="uint" value="100"/><property name="position-locked" type="bool" value="true"/><property name="size" type="uint" value="30"/><property name="plugin-ids" type="array"><value type="int" value="1"/><value type="int" value="2"/><value type="int" value="3"/><value type="int" value="4"/><value type="int" value="5"/></property></property></property><property name="plugins" type="empty"><property name="plugin-1" type="string" value="applicationsmenu"/><property name="plugin-2" type="string" value="tasklist"/><property name="plugin-3" type="string" value="launcher"><property name="items" type="array"><value type="string" value="orbit-terminal.desktop"/></property></property><property name="plugin-4" type="string" value="systray"/><property name="plugin-5" type="string" value="clock"/></property></channel>
ORBIT_PANEL
mkdir -p {escape(str((home_dir or HOME) / '.config/autostart'))} {escape(str(home_dir or HOME / '.config/xfce4/panel/launcher-3'))}
cat > {escape(str((home_dir or HOME) / '.config/xfce4/panel/launcher-3/orbit-terminal.desktop'))} <<'ORBIT_LAUNCH'
[Desktop Entry]
Type=Application
Name=Terminal
Exec=xfce4-terminal
Icon=utilities-terminal
ORBIT_LAUNCH
mkdir -p {escape(str(work_dir or WORK / 'inputs'))} {escape(str(home_dir or HOME / 'Desktop'))}
ln -sfn {escape(str(work_dir or WORK / 'inputs'))} {escape(str((home_dir or HOME) / 'Desktop/Inputs'))}
xfconf-query -c xfce4-keyboard-shortcuts -p /xkb/layout -s gb -n -t string >/dev/null 2>&1 || true
"""


def desktop_start_commands(geometry='1600x900', home_dir=None):
    validate_geometry(geometry)
    home = Path(home_dir or HOME)
    return [
        ['Xtigervnc', ':1', '-geometry', geometry, '-depth', '24', '-localhost', 'yes', '-rfbauth', str(home / '.vnc/passwd'), '-SecurityTypes', 'VncAuth'],
        ['websockify', '--web', '/usr/share/novnc', '127.0.0.1:6901', '127.0.0.1:5901'],
    ]


def desktop_view_url(port, password):
    return f'http://127.0.0.1:{int(port)}/vnc.html?autoconnect=true&resize=scale&password={password}'


def desktop_installed():
    return bool(shutil.which('Xtigervnc'))


def desktop_running():
    GUI[:] = [p for p in GUI if p.poll() is None]
    return len(GUI) == 2


def port_open(port, host='127.0.0.1'):
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


async def wait_ports(ports, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if all(port_open(p) for p in ports):
            return True
        await aio.sleep(0.25)
    return False


def _is_stale_desktop(cmdline):
    args = list(cmdline or [])
    if not args:
        return False
    joined = ' '.join(args)
    exe = Path(args[0]).name.lower()
    if exe == 'xtigervnc' or 'xtigervnc' in joined.lower():
        return ':1' in args and str(HOME / '.vnc/passwd') in joined
    return ('websockify' in exe or 'websockify' in joined.lower()) and '127.0.0.1:6901' in joined and '127.0.0.1:5901' in joined


async def stop_stale_desktop():
    """Stop desktop processes left behind by an earlier agent process."""
    stale = []
    for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
        try:
            if proc.pid in (os.getpid(), os.getppid()):
                continue
            if _is_stale_desktop(proc.info.get('cmdline') or []):
                proc.terminate()
                stale.append(proc)
        except (psutil.Error, OSError):
            continue
    if stale:
        await aio.sleep(0.5)
        for proc in stale:
            try:
                if proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE:
                    proc.kill()
            except (psutil.Error, OSError):
                pass
        await aio.sleep(0.3)


async def stop_desktop():
    for proc in GUI:
        if proc and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
    await aio.sleep(0.3)
    for proc in GUI:
        if proc and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    GUI.clear()
    await stop_stale_desktop()


async def start_desktop(geometry='1600x900', reuse=False):
    try:
        validate_geometry(geometry)
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc))
    if DEMO:
        raise web.HTTPBadRequest(text='The demo machine has no desktop.')
    if not (desktop_installed() and (HOME / '.vnc/passwd').exists() and (HOME / '.vnc/xstartup').exists()):
        raise web.HTTPBadRequest(text='Install the desktop first.')
    global GEOMETRY, PASSWORD
    if reuse and desktop_running():
        if not PASSWORD:
            write_vnc_passwd()
        return dict(running=True, password=PASSWORD, geometry=GEOMETRY)
    await stop_desktop()
    if not PASSWORD:
        write_vnc_passwd()
    log = open(STATE / 'desktop.log', 'ab')
    for argv in desktop_start_commands(geometry):
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, cwd=str(HOME), env=env())
        GUI.append(proc)
    if not await wait_ports([5901, 6901], 15):
        await stop_desktop()
        raise web.HTTPInternalServerError(text='The desktop did not start. Check ~/.orbit/desktop.log.')
    GEOMETRY = geometry
    ensure_symlink()
    return dict(running=True, password=PASSWORD, geometry=GEOMETRY)


def shortcut(name, command, icon='utilities-terminal'):
    label = re.sub(r'[^A-Za-z0-9_. -]', '', str(name)).strip().replace(' ', '-')
    if not label:
        raise web.HTTPBadRequest(text='Invalid shortcut.')
    desktop = HOME / 'Desktop'
    desktop.mkdir(parents=True, exist_ok=True)
    content = f"[Desktop Entry]\nType=Application\nName={name}\nExec=bash -lc {shlex.quote(command)}\nIcon={icon}\nTerminal=false\n"
    path = desktop / (label + '.desktop')
    path.write_text(content)
    path.chmod(0o755)
    autostart = HOME / '.config/autostart'
    autostart.mkdir(parents=True, exist_ok=True)
    (autostart / (label + '.desktop')).write_text(content)
    return path


def app_installed(app):
    checks = {
        'desktop': lambda: desktop_installed(),
        'ollama': lambda: bool(shutil.which('ollama')),
        'lmstudio': lambda: (HOME / 'Applications/LM-Studio.AppImage').exists() or (HOME / '.lmstudio').exists(),
        'blender': lambda: bool(shutil.which('blender')) or (HOME / 'Applications/blender').exists(),
        'comfyui': lambda: (HOME / 'ComfyUI/main.py').exists(),
    }
    return bool(checks[app]())


APPS = [
    ('desktop', 'Desktop', 'XFCE desktop in your browser', '~1.2 GB', 'A full Linux desktop in the Desktop tab.'),
    ('ollama', 'Ollama', 'Run language models from a terminal', '~1.5 GB', 'Local language model runner.'),
    ('lmstudio', 'LM Studio', 'Download and run language models', '~400 MB', 'Desktop app for local models.'),
    ('blender', 'Blender', '3D modelling and rendering', '~350 MB', 'Blender 4.3 with software OpenGL.'),
    ('comfyui', 'ComfyUI', 'Node-based image generation', '~2 GB + models', 'Starts a local web interface on port 8188.'),
]


def apt(app):
    return 'sudo ' if not DEMO and os.geteuid() else ''


def app_script(app):
    p = apt(app)
    mk = str(HOME / 'Applications')
    if app == 'ollama':
        return sudo_precheck(p, 'Ollama') + f"""{p}sh -c 'curl -fsSL https://ollama.com/install.sh | sh'
mkdir -p {shlex.quote(mk)}
cat > {shlex.quote(mk + '/Ollama.desktop')} <<'EOF'
[Desktop Entry]
Type=Application
Name=Ollama
Exec=bash -lc 'ollama run qwen2.5:7b'
Icon=utilities-terminal
Terminal=true
EOF
"""
    if app == 'lmstudio':
        return f"""mkdir -p {shlex.quote(mk)}
url=$(curl -fsSL https://lmstudio.ai/download | grep -oE 'https://[^" ]+\\.AppImage[^" ]*' | head -1)
if [ -z "$url" ]; then echo "Could not find the LM Studio download link. Download LM Studio in the remote desktop from https://lmstudio.ai/download"; exit 1; fi
curl -fL "$url" -o {shlex.quote(mk + '/LM-Studio.AppImage')}
chmod +x {shlex.quote(mk + '/LM-Studio.AppImage')}
python3 -m pip install -q lmstudio
cat > {shlex.quote(mk + '/LM-Studio.desktop')} <<'EOF'
[Desktop Entry]
Type=Application
Name=LM Studio
Exec=bash -lc '~/Applications/LM-Studio.AppImage --no-sandbox'
Icon=utilities-terminal
Terminal=false
EOF
"""
    if app == 'blender':
        return sudo_precheck(p, 'Blender') + f"""mkdir -p {shlex.quote(mk)}
curl -fL https://download.blender.org/release/Blender4.3/blender-4.3.2-linux-x64.tar.xz -o /tmp/orbit-blender.tar.xz
rm -rf {shlex.quote(mk + '/blender')}
tar -xJf /tmp/orbit-blender.tar.xz -C {shlex.quote(mk)}
mv {shlex.quote(mk + '/blender-4.3.2-linux-x64')} {shlex.quote(mk + '/blender')}
{p}ln -sfn {shlex.quote(mk + '/blender/blender')} /usr/local/bin/blender
cat > {shlex.quote(mk + '/Blender.desktop')} <<'EOF'
[Desktop Entry]
Type=Application
Name=Blender
Exec=bash -lc '~/Applications/blender/blender'
Icon=blender
Terminal=false
EOF
"""
    if app == 'comfyui':
        return f"""if [ ! -f "$HOME/ComfyUI/main.py" ]; then git clone https://github.com/comfyanonymous/ComfyUI "$HOME/ComfyUI"; fi
python3 -m pip install -q -r "$HOME/ComfyUI/requirements.txt"
mkdir -p {shlex.quote(mk)}
cat > {shlex.quote(mk + '/ComfyUI.desktop')} <<'EOF'
[Desktop Entry]
Type=Application
Name=ComfyUI
Exec=bash -lc 'cd ~/ComfyUI && python3 main.py --listen 127.0.0.1 --port 8188'
Icon=applications-graphics
Terminal=true
EOF
"""
    raise web.HTTPNotFound(text='Unknown app.')


def save_secrets(data):
    incoming = data.get('env', {})
    check(isinstance(incoming, dict), 'env must be an object.')
    for key, value in incoming.items():
        check(isinstance(key, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{1,63}', key), 'Invalid secret key.')
        check(isinstance(value, str) and '\x00' not in value, 'Invalid secret value.')
    old_keys = set(APPLIED_KEYS)
    ENV.clear()
    ENV.update(incoming)
    for k in old_keys - ENV.keys():
        os.environ.pop(k, None)
    APPLIED_KEYS.clear()
    APPLIED_KEYS.update(ENV)
    lines = ''.join(f'export {k}={shlex.quote(v)}\n' for k, v in sorted(ENV.items()))
    private_write(STATE / 'env', lines, 0o600)
    private_write(STATE / 'env.json', json.dumps(ENV), 0o600)
    os.environ.update(ENV)
    return len(ENV)


async def terminal(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    p = ptyprocess.PtyProcessUnicode.spawn(['/bin/bash', '-l'], cwd=str(WORK), env=env())
    async def output():
        try:
            while True:
                data = await aio.to_thread(p.read, 4096)
                await ws.send_json(dict(type='out', data=data))
        except (EOFError, OSError):
            if not ws.closed:
                await ws.send_json(dict(type='exit', code=await aio.to_thread(p.wait)))
                await ws.close()
        except aio.CancelledError:
            pass
    reader = aio.create_task(output())
    try:
        async for msg in ws:
            try:
                data = msg.json()
                if data.get('type') == 'in':
                    p.write(str(data.get('data', '')))
                elif data.get('type') == 'resize':
                    p.setwinsize(max(1, int(data.get('rows', 24))), max(1, int(data.get('cols', 80))))
            except Exception:
                pass
    finally:
        reader.cancel()
        try:
            # Kill first: ptyprocess.close() can block in waitpid, which must never block the event loop.
            os.killpg(p.pid, signal.SIGKILL)
        except Exception:
            try:
                p.kill(signal.SIGKILL)
            except Exception:
                pass
        try:
            await aio.wait_for(aio.to_thread(p.close, True), 3)
        except Exception:
            pass
    return ws


async def ping(request):
    return reply(dict(ok=True, version='1'))


async def shutdown(request):
    async def leave():
        await stop_desktop()
        for item in JOBS.values():
            if item['running']:
                item['_task'].cancel()
        await aio.sleep(0.15)
        os.kill(os.getpid(), signal.SIGTERM)
    aio.get_running_loop().create_task(leave())
    return reply(dict(ok=True))


def gpu_info():
    try:
        out = subprocess.run(['nvidia-smi', '--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw', '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=4, check=True).stdout
        gpus = []
        def num(value):
            try:
                return float(value)
            except ValueError:
                return 0.0
        for line in out.strip().splitlines():
            parts = [x.strip() for x in line.split(',', 5)]
            if len(parts) == 6:
                gpus.append(dict(name=parts[0], util_percent=num(parts[1]), mem_used_mb=num(parts[2]), mem_total_mb=num(parts[3]), temp_c=num(parts[4]), power_w=num(parts[5])))
        return gpus, True
    except Exception:
        return [], False


async def sys_info(request):
    vm = psutil.virtual_memory()
    du = shutil.disk_usage(WORK)
    gpus, smi = gpu_info()
    provider = 'runpod' if Path('/runpod-volume').exists() or os.getenv('RUNPOD_POD_ID') else 'linux'
    return reply(dict(hostname=socket.gethostname(), provider=provider, os=platform.platform(), python=platform.python_version(),
        uptime_s=max(0, int(time.time() - psutil.boot_time())), cpu_percent=psutil.cpu_percent(interval=None), cores=psutil.cpu_count() or 1,
        ram_used_mb=round(vm.used / 1048576, 1), ram_total_mb=round(vm.total / 1048576, 1), disk_used_gb=round(du.used / 1073741824, 2),
        disk_total_gb=round(du.total / 1073741824, 2), work_dir=str(WORK), inputs_dir=str(INPUTS),
        desktop=dict(installed=desktop_installed(), running=desktop_running()), secret_keys=sorted(ENV), gpu=gpus, nvidia_smi_ok=smi))


async def exec_cmd(request):
    return reply(await execute(await request.json()))


async def job_start(request):
    return job(await request.json())


async def job_get(request):
    item = JOBS.get(request.match_info['id'])
    if not item:
        raise web.HTTPNotFound(text='Job not found.')
    return reply(dict(id=item['id'], running=item['running'], exit_code=item['exit_code'], output=list(item['output']), created_at=item['created_at']))


async def job_stop(request):
    item = JOBS.get(request.match_info['id'])
    if not item:
        raise web.HTTPNotFound(text='Job not found.')
    if item['running']:
        item['_task'].cancel()
    return reply(dict(ok=True))


async def secrets_post(request):
    try:
        count = save_secrets(await request.json())
    except web.HTTPException:
        raise
    except Exception:
        raise web.HTTPBadRequest(text='Invalid secrets.')
    return reply(dict(count=count))


async def secrets_get(request):
    return reply(dict(keys=sorted(ENV)))


def input_dest(dest):
    check(isinstance(dest, str) and re.fullmatch(r'[A-Za-z0-9_.-]+', dest) and dest not in ('.', '..'), 'Invalid input folder.')
    return dest


async def inputs_manifest(request):
    items, count = {}, 0
    for top in sorted(INPUTS.iterdir()) if INPUTS.exists() else []:
        if not top.is_dir() or top.is_symlink():
            continue
        files = {}
        for root, dirs, names in os.walk(top, followlinks=False):
            dirs[:] = [x for x in dirs if not (Path(root) / x).is_symlink()]
            for fname in names:
                fp = Path(root) / fname
                if fp.is_symlink() or count >= 50000:
                    continue
                try:
                    files[str(fp.relative_to(top))] = await aio.to_thread(file_hash, fp)
                except OSError:
                    continue
                count += 1
        if files:
            items[top.name] = files
    return reply(dict(inputs_dir=str(INPUTS), items=items))


def file_hash(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1048576), b''):
            h.update(chunk)
    return h.hexdigest()


async def inputs_file(request):
    dest = input_dest(request.query.get('dest'))
    base = (INPUTS / dest).resolve()
    target = child(base, request.query.get('path'))
    check(within(target, base), 'Invalid input path.')
    reader = await request.multipart()
    part = await reader.next()
    while part is not None and part.name != 'file':
        part = await reader.next()
    if part is None:
        raise web.HTTPBadRequest(text='Missing file.')
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent)
    h = hashlib.sha256()
    try:
        with os.fdopen(fd, 'wb') as out:
            while True:
                chunk = await part.read_chunk(262144)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return reply(dict(ok=True, sha256=h.hexdigest()))


async def inputs_folder(request):
    dest = input_dest((await request.json()).get('dest'))
    (INPUTS / dest).mkdir(parents=True, exist_ok=True)
    return reply(dict(ok=True))


async def inputs_cleanup(request):
    keep = (await request.json()).get('keep', {})
    check(isinstance(keep, dict), 'keep must be an object.')
    wanted = {}
    for dest, rels in keep.items():
        input_dest(dest)
        check(isinstance(rels, list), 'Invalid keep list.')
        wanted[dest] = {str(child((INPUTS / dest).resolve(), r).relative_to((INPUTS / dest).resolve())) for r in rels}
    removed = 0
    for top in list(INPUTS.iterdir()) if INPUTS.exists() else []:
        if not top.is_dir() or top.is_symlink():
            continue
        allowed = wanted.get(top.name, set())
        for root, dirs, names in os.walk(top, topdown=False, followlinks=False):
            rootp = Path(root)
            for fname in names:
                fp = rootp / fname
                if fp.is_symlink() or str(fp.relative_to(top)) not in allowed:
                    try:
                        fp.unlink()
                        removed += 1
                    except OSError:
                        pass
            for dname in dirs:
                dp = rootp / dname
                try:
                    if dp.is_symlink() or not any(dp.iterdir()):
                        dp.unlink() if dp.is_symlink() else dp.rmdir()
                except OSError:
                    pass
        if top.name not in wanted:
            try:
                top.rmdir()
            except OSError:
                pass
    return reply(dict(ok=True, removed=removed))


async def inputs_list(request):
    out = []
    for top in sorted(INPUTS.iterdir()) if INPUTS.exists() else []:
        if not top.is_dir() or top.is_symlink():
            continue
        count, size = 0, 0
        for root, dirs, names in os.walk(top, followlinks=False):
            dirs[:] = [x for x in dirs if not (Path(root) / x).is_symlink()]
            for fname in names:
                fp = Path(root) / fname
                if not fp.is_symlink():
                    count += 1
                    size += fp.stat().st_size
        out.append(dict(dest=top.name, files=count, size_bytes=size))
    return reply(out)


IMAGE_EXT = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.svg'}
TEXT_EXT = {'.txt', '.md', '.py', '.js', '.ts', '.json', '.yaml', '.yml', '.toml', '.ini', '.cfg', '.conf', '.sh', '.css', '.html', '.xml', '.csv', '.log', '.tex', '.c', '.cpp', '.h', '.rs', '.go', '.java'}


def looks_text(path, size):
    if size > 2 * 1024 * 1024:
        return False
    if path.suffix.lower() in IMAGE_EXT:
        return False
    if path.suffix.lower() in TEXT_EXT:
        return True
    try:
        with open(path, 'rb') as f:
            sample = f.read(2048)
        return b'\x00' not in sample
    except OSError:
        return False


async def files_list(request):
    p = safe(request.query.get('path') or '.')
    if not p.exists():
        raise web.HTTPNotFound(text='Path not found.')
    if not p.is_dir():
        raise web.HTTPBadRequest(text='Not a folder.')
    entries = []
    for item in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
        try:
            st = item.stat()
            is_dir = item.is_dir()
            entries.append(dict(name=item.name, path=str(item), kind='folder' if is_dir else ('file' if item.is_file() else 'other'), size=0 if is_dir else st.st_size, mtime=st.st_mtime, is_image=item.suffix.lower() in IMAGE_EXT, is_text=False if is_dir else looks_text(item, st.st_size)))
        except OSError:
            continue
    return reply(dict(path=str(p), entries=entries))


async def file_get(request):
    p = safe(request.query.get('path'))
    if not p.is_file():
        raise web.HTTPNotFound(text='File not found.')
    if request.query.get('raw') in ('1', 'true'):
        return web.FileResponse(p, headers={'Content-Disposition': 'inline; filename="' + re.sub(r'[^A-Za-z0-9_.-]', '_', p.name) + '"'})
    st = p.stat()
    if p.suffix.lower() in IMAGE_EXT or not looks_text(p, st.st_size):
        if st.st_size > 50 * 1024 * 1024:
            raise web.HTTPRequestEntityTooLarge(max_size=50 * 1024 * 1024, actual_size=st.st_size)
        import base64
        return reply(dict(path=str(p), size=st.st_size, mtime=st.st_mtime, binary=True, content=base64.b64encode(p.read_bytes()).decode(), is_image=p.suffix.lower() in IMAGE_EXT))
    return reply(dict(path=str(p), size=st.st_size, mtime=st.st_mtime, binary=False, content=p.read_text(errors='replace'), is_image=False))


async def file_put(request):
    p = safe(request.query.get('path'), write=True)
    if p.exists() and p.is_dir():
        raise web.HTTPBadRequest(text='Path is a folder.')
    if request.content_type and request.content_type.startswith('application/json'):
        body = await request.json()
        data = str(body.get('content', '')).encode()
    else:
        data = await request.read()
    if len(data) > 50 * 1024 * 1024:
        raise web.HTTPRequestEntityTooLarge(max_size=50 * 1024 * 1024, actual_size=len(data))
    p.parent.mkdir(parents=True, exist_ok=True)
    private_write(p, data, 0o644)
    return reply(dict(ok=True, size=len(data), path=str(p)))


async def file_upload(request):
    folder = safe(request.query.get('path') or '.', write=True)
    if not folder.is_dir():
        raise web.HTTPBadRequest(text='Target is not a folder.')
    reader = await request.multipart()
    part = await reader.next()
    while part is not None and part.name != 'file':
        part = await reader.next()
    if part is None:
        raise web.HTTPBadRequest(text='Missing file.')
    fname = re.sub(r'[^A-Za-z0-9_. -]', '_', Path(part.filename or 'upload.txt').name)
    check(fname not in ('', '.', '..'), 'Invalid file name.')
    target = safe(folder / fname, write=True)
    fd, tmp = tempfile.mkstemp(dir=folder)
    size = 0
    try:
        with os.fdopen(fd, 'wb') as out:
            while True:
                chunk = await part.read_chunk(262144)
                if not chunk:
                    break
                out.write(chunk)
                size += len(chunk)
        os.replace(tmp, target)
        os.chmod(target, 0o644)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return reply(dict(ok=True, path=str(target), size=size))


async def file_delete(request):
    p = safe(request.query.get('path'), write=True)
    if p in (HOME, WORK, Path('/tmp').resolve()) or not p.exists():
        raise web.HTTPBadRequest(text='Cannot delete this path.')
    if p.is_dir() and not p.is_symlink():
        try:
            p.rmdir()
        except OSError:
            raise web.HTTPBadRequest(text='Folder is not empty.')
    else:
        p.unlink()
    return reply(dict(ok=True))


async def mkdir_route(request):
    p = safe((await request.json()).get('path'), write=True)
    if p.exists():
        raise web.HTTPConflict(text='Already exists.')
    p.mkdir(parents=True)
    return reply(dict(ok=True, path=str(p)))


async def rename_route(request):
    data = await request.json()
    src, dst = safe(data.get('from'), write=True), safe(data.get('to'), write=True)
    if not src.exists():
        raise web.HTTPNotFound(text='Path not found.')
    if dst.exists():
        raise web.HTTPConflict(text='Target already exists.')
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    return reply(dict(ok=True, path=str(dst)))


async def pip_route(request):
    packages = (await request.json()).get('packages', [])
    if isinstance(packages, str):
        packages = shlex.split(packages)
    check(isinstance(packages, list) and all(isinstance(x, str) and re.fullmatch(r'[A-Za-z0-9_.\[\]=<>!~+-]+', x) for x in packages) and packages, 'Enter package names.')
    return job(dict(cmd='python3 -m pip install ' + ' '.join(shlex.quote(x) for x in packages)))


async def procs_route(request):
    rows = []
    for p in psutil.process_iter(['pid', 'username', 'name', 'cmdline', 'cpu_percent', 'memory_info']):
        try:
            info = p.info
            rows.append(dict(pid=info['pid'], user=info.get('username') or '', cpu=info.get('cpu_percent') or 0.0, mem_mb=round((info.get('memory_info').rss if info.get('memory_info') else 0) / 1048576, 1), name=info.get('name') or '', cmd=' '.join(info.get('cmdline') or [])[:300]))
        except Exception:
            continue
    rows.sort(key=lambda x: x['cpu'], reverse=True)
    return reply(rows[:15])


async def kill_route(request):
    pid = int((await request.json()).get('pid', 0))
    if pid <= 1 or pid in (os.getpid(), os.getppid()):
        raise web.HTTPBadRequest(text='Cannot stop that process.')
    try:
        psutil.Process(pid).kill()
    except psutil.NoSuchProcess:
        pass
    except Exception:
        raise web.HTTPForbidden(text='Could not stop that process.')
    return reply(dict(ok=True))


async def desktop_status(request):
    return reply(dict(installed=desktop_installed(), running=desktop_running(), geometry=GEOMETRY, vnc_port=5901, web_port=6901, display=':1'))


async def desktop_install(request):
    global PASSWORD
    if DEMO:
        raise web.HTTPBadRequest(text='The demo machine has no desktop.')
    PASSWORD = PASSWORD or secrets.token_hex(4)
    save_vnc_password()
    script = desktop_install_script(root=(os.geteuid() == 0), work_dir=WORK, home_dir=HOME, password=PASSWORD)
    async def after():
        try:
            await start_desktop(GEOMETRY)
        except Exception as exc:
            # Files are installed even when no graphical server can be started.
            raise RuntimeError('Desktop files installed, but the desktop did not start: ' + str(exc))
    return job(dict(cmd=script, timeout_s=600), after=after, marker='desktop')


async def desktop_start_route(request):
    data = await request.json() if request.can_read_body else {}
    try:
        return reply(await start_desktop(data.get('geometry', '1600x900'), bool(data.get('reuse'))))
    except web.HTTPException:
        raise
    except Exception as exc:
        raise web.HTTPBadRequest(text=str(exc))


async def desktop_stop_route(request):
    await stop_desktop()
    return reply(dict(ok=True, running=False))


async def clipboard(request):
    if DEMO:
        raise web.HTTPBadRequest(text='The demo machine has no desktop.')
    if request.method == 'GET':
        if not desktop_running():
            return reply(dict(text=''))
        try:
            proc = await aio.create_subprocess_exec('xclip', '-selection', 'clipboard', '-o', stdin=subprocess.DEVNULL, stdout=aio.subprocess.PIPE, stderr=aio.subprocess.DEVNULL, env=dict(env(), DISPLAY=':1'))
            out, _ = await aio.wait_for(proc.communicate(), 5)
            return reply(dict(text=out.decode(errors='replace')))
        except Exception:
            return reply(dict(text=''))
    text = str((await request.json()).get('text', ''))
    proc = await aio.create_subprocess_exec('xclip', '-selection', 'clipboard', '-i', stdin=aio.subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=dict(env(), DISPLAY=':1'))
    await aio.wait_for(proc.communicate(text.encode()), 5)
    return reply(dict(ok=True))


async def desktop_launch(request):
    cmd = (await request.json()).get('cmd', '')
    if DEMO:
        raise web.HTTPBadRequest(text='The demo machine has no desktop.')
    if not isinstance(cmd, str) or not cmd.strip():
        raise web.HTTPBadRequest(text='No command.')
    subprocess.Popen(['/bin/bash', '-lc', cmd], cwd=str(WORK), env=dict(env(), DISPLAY=':1'), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return reply(dict(ok=True))


async def desktop_shortcut(request):
    data = await request.json()
    try:
        path = shortcut(data.get('name', ''), data.get('exec', ''), data.get('icon') or 'utilities-terminal')
    except web.HTTPException:
        raise
    except Exception as exc:
        raise web.HTTPBadRequest(text=str(exc))
    return reply(dict(ok=True, path=str(path)))


async def apps_route(request):
    return reply([dict(id=id, name=label, installed=app_installed(id), size_hint=size, description=desc) for id, label, desc, size, _ in APPS])


async def app_install(request):
    app = request.match_info['app']
    if app == 'desktop':
        return await desktop_install(request)
    if app not in [a[0] for a in APPS]:
        raise web.HTTPNotFound(text='Unknown app.')
    if DEMO:
        return job(dict(cmd="echo 'Apps cannot be installed on the demo machine. Add a Linux machine.' >&2; exit 1"))
    async def after():
        launch = {'ollama': 'ollama run qwen2.5:7b', 'lmstudio': '~/Applications/LM-Studio.AppImage --no-sandbox', 'blender': '~/Applications/blender/blender', 'comfyui': 'cd ~/ComfyUI && python3 main.py --listen 127.0.0.1 --port 8188'}[app]
        try:
            shortcut(dict(ollama='Ollama', lmstudio='LM Studio', blender='Blender', comfyui='ComfyUI')[app], launch)
        except Exception:
            pass
    return job(dict(cmd=app_script(app), timeout_s=600), after=after, marker=app)


def script_name(value):
    value = str(value or '')
    if value.endswith('.py'):
        value = value[:-3]
    check(bool(re.fullmatch(r'[A-Za-z0-9_.-]+', value)) and value not in ('.', '..'), 'Invalid script name.')
    return value


async def script_save(request):
    data = await request.json()
    nm = script_name(data.get('name'))
    code = data.get('code', '')
    check(isinstance(code, str), 'Invalid code.')
    target = WORK / 'scripts' / (nm + '.py')
    private_write(target, code, 0o644)
    return reply(dict(ok=True, name=nm, path=str(target)))


async def script_list(request):
    return reply([dict(name=p.stem) for p in sorted((WORK / 'scripts').glob('*.py'))])


async def script_run(request):
    data = await request.json()
    nm = script_name(data.get('name'))
    target = WORK / 'scripts' / (nm + '.py')
    if not target.is_file():
        raise web.HTTPNotFound(text='Script not found.')
    args = data.get('args') or ''
    if isinstance(args, list):
        argv = [str(x) for x in args]
    else:
        check(isinstance(args, str) and '\x00' not in args, 'Invalid arguments.')
        try:
            argv = shlex.split(args)
        except ValueError:
            raise web.HTTPBadRequest(text='Check the quotes in the arguments.')
    cmd = f'python3 {shlex.quote(str(target))}' + ''.join(' ' + shlex.quote(a) for a in argv)
    return job(dict(cmd=cmd, cwd=str(WORK), timeout_s=600))


async def script_delete(request):
    nm = script_name(request.query.get('name'))
    target = WORK / 'scripts' / (nm + '.py')
    if not target.is_file():
        raise web.HTTPNotFound(text='Script not found.')
    target.unlink()
    return reply(dict(ok=True))


SNAP = Path(tempfile.gettempdir()) / 'orbit_snap.tgz'


async def snapshot_make(request):
    if not WORK.is_dir():
        raise web.HTTPBadRequest(text='No work folder.')
    proc = await aio.create_subprocess_exec('tar', 'czf', str(SNAP), '-C', str(WORK), '.', stdout=aio.subprocess.DEVNULL, stderr=aio.subprocess.PIPE)
    _, err = await aio.wait_for(proc.communicate(), 300)
    if proc.returncode:
        raise web.HTTPInternalServerError(text='Snapshot failed: ' + err.decode(errors='replace')[:200])
    return reply(dict(ok=True, size=SNAP.stat().st_size))


async def snapshot_download(request):
    if not SNAP.is_file():
        raise web.HTTPNotFound(text='No snapshot yet.')
    named = re.sub(r'[^A-Za-z0-9_.-]', '_', request.query.get('name') or 'orbit-snapshot.tar.gz')
    if not named.endswith('.tgz') and not named.endswith('.tar.gz'):
        named += '.tgz'
    return web.FileResponse(SNAP, headers={'Content-Disposition': f'attachment; filename="{named}"'})


async def snapshot_restore(request):
    body = await request.read()
    if len(body) > 4 * 1024 * 1024 * 1024:
        raise web.HTTPRequestEntityTooLarge()
    try:
        tf = tarfile.open(fileobj=io.BytesIO(body), mode='r:*')
    except Exception:
        raise web.HTTPBadRequest(text='Not a valid snapshot archive.')
    with tf:
        members = tf.getmembers()
        for member in members:
            pure = Path(member.name)
            if member.name.startswith('/') or '..' in pure.parts or member.name.startswith('\\') or not (member.isfile() or member.isdir()):
                raise web.HTTPBadRequest(text='Unsafe path in snapshot archive.')
        count = 0
        for member in members:
            rel = Path(member.name)
            if str(rel) in ('.', ''):
                continue
            candidate = (WORK / rel).resolve()
            if within(candidate, INPUTS):
                # Inputs are read-only and managed by the data sync, not snapshots.
                continue
            target = safe(WORK / rel, write=True)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                if member.size > 1073741824:
                    raise web.HTTPBadRequest(text='Snapshot file is too large.')
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tf.extractfile(member)
                if source is None:
                    continue
                with source, open(target, 'wb') as out:
                    shutil.copyfileobj(source, out, 1048576)
                os.chmod(target, member.mode & 0o777 or 0o644)
                count += 1
    return reply(dict(ok=True, files=count))


def make_app(token, port, work, state, inputs):
    global TOKEN, PORT, WORK, STATE, INPUTS
    TOKEN, PORT, WORK, STATE, INPUTS = token, port, work, state, inputs
    app = web.Application(client_max_size=4 * 1024 * 1024 * 1024)
    @web.middleware
    async def auth(request, handler):
        if request.path == '/api/ping':
            return await handler(request)
        supplied = request.headers.get('X-Orbit-Token', '')
        if not TOKEN or not secrets.compare_digest(supplied, TOKEN):
            return web.json_response(dict(error='Unauthorized'), status=401)
        return await handler(request)
    app.middlewares.append(auth)
    r = app.router
    r.add_get('/api/ping', ping); r.add_get('/api/sys', sys_info)
    r.add_post('/api/exec', exec_cmd); r.add_post('/api/jobs', job_start); r.add_get('/api/jobs/{id}', job_get); r.add_post('/api/jobs/{id}/stop', job_stop)
    r.add_get('/api/ws/term', terminal)
    r.add_post('/api/secrets', secrets_post); r.add_get('/api/secrets', secrets_get)
    r.add_get('/api/inputs/manifest', inputs_manifest); r.add_post('/api/inputs/file', inputs_file); r.add_post('/api/inputs/folder', inputs_folder); r.add_post('/api/inputs/cleanup', inputs_cleanup); r.add_get('/api/inputs', inputs_list)
    r.add_get('/api/files', files_list); r.add_get('/api/file', file_get); r.add_put('/api/file', file_put); r.add_post('/api/upload', file_upload); r.add_delete('/api/file', file_delete)
    r.add_post('/api/mkdir', mkdir_route); r.add_post('/api/rename', rename_route)
    r.add_post('/api/pip', pip_route); r.add_get('/api/procs', procs_route); r.add_post('/api/kill', kill_route)
    r.add_get('/api/desktop', desktop_status); r.add_post('/api/desktop/install', desktop_install); r.add_post('/api/desktop/start', desktop_start_route); r.add_post('/api/desktop/stop', desktop_stop_route)
    r.add_post('/api/desktop/clipboard', clipboard); r.add_get('/api/desktop/clipboard', clipboard); r.add_post('/api/desktop/launch', desktop_launch); r.add_post('/api/desktop/shortcut', desktop_shortcut)
    r.add_get('/api/apps', apps_route); r.add_post('/api/apps/{app}/install', app_install)
    r.add_post('/api/scripts/save', script_save); r.add_post('/api/scripts/run', script_run); r.add_get('/api/scripts', script_list); r.add_delete('/api/scripts', script_delete)
    r.add_post('/api/snapshot', snapshot_make); r.add_get('/api/snapshot/download', snapshot_download); r.add_post('/api/snapshot/restore', snapshot_restore)
    r.add_post('/api/shutdown', shutdown)
    return app


def initialise(work, state):
    global WORK, STATE, INPUTS
    WORK, STATE, INPUTS = work, state, work / 'inputs'
    for p in (WORK, INPUTS, WORK / 'scripts', STATE):
        p.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(STATE, 0o700)
    except OSError:
        pass
    load_vnc_password(state)
    envfile = STATE / 'env'
    if not envfile.exists():
        private_write(envfile, '', 0o600)
    else:
        envfile.chmod(0o600)
        try:
            for line in envfile.read_text().splitlines():
                m = re.match(r"export ([A-Z][A-Z0-9_]{1,63})=('.*'|.*)$", line)
                if m:
                    parts = shlex.split(m.group(2))
                    if parts:
                        ENV[m.group(1)] = parts[0]
        except Exception:
            pass
        APPLIED_KEYS.clear()
        APPLIED_KEYS.update(ENV)
        os.environ.update(ENV)
    if not DEMO and not os.getenv('ORBIT_STATE_DIR'):
        bashrc = HOME / '.bashrc'
        marker = '[ -f ~/.orbit/env ] && . ~/.orbit/env'
        try:
            text = bashrc.read_text() if bashrc.exists() else ''
            if marker not in text:
                with bashrc.open('a') as f:
                    f.write(('\n' if text and not text.endswith('\n') else '') + marker + '\n')
        except OSError:
            pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--token', required=True)
    parser.add_argument('--work-dir', default=str(HOME / 'orbit/work'))
    args = parser.parse_args()
    work = Path(args.work_dir).expanduser().resolve()
    state = Path(os.getenv('ORBIT_STATE_DIR') or (work.parent / 'demo-state' if DEMO else HOME / '.orbit')).expanduser().resolve()
    initialise(work, state)
    print(f'Orbit agent v1 on 127.0.0.1:{args.port} (work: {work})', flush=True)
    web.run_app(make_app(args.token, args.port, work, state, work / 'inputs'), host='127.0.0.1', port=args.port, access_log=None, print=None)


if __name__ == '__main__':
    main()
