# Orbit

Orbit is a macOS-first local dashboard for Linux machines. It runs on your laptop at `http://127.0.0.1:8766` and gives you one place to start machines, open a Linux desktop in a tab, use a terminal, manage files, run Python scripts, install apps, keep encrypted secrets, attach data as Inputs, and start Kaggle notebook runs through Kaggle's official API.

The framework of Orbit — the FastAPI backend, the remote Linux agent and the local web UI — was built with GPT-6.3 Astra.

Orbit is a control surface for machines and accounts you already have. It does not host GPU machines, resell compute, open public tunnels, or automate websites. Everything runs locally on this laptop and talks only to your own machine, or to your own RunPod / Kaggle account.

## Requirements

- macOS 12 or newer. No Xcode and no command line developer tools are needed.
- Python 3.11 (3.10+ should work; tested with 3.11).
- An internet connection for installing packages and for remote downloads.
- Linux target machines (SSH and RunPod): Ubuntu or Debian based, with `python3` and `python3-venv` installed (on Ubuntu/Debian: `sudo apt install python3 python3-venv`). Installing the desktop and apps needs `root` or passwordless `sudo` on the machine. SSH machines need an NVIDIA GPU and drivers already installed to show a GPU.
- A RunPod account for RunPod GPU machines, and a Kaggle account for Kaggle notebook runs. Both are optional; the demo machine needs neither.

## Install and run

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt
./run.sh
```

`./run.sh` starts Orbit and opens it. If `pywebview` is available, Orbit uses a native window; otherwise it opens your default browser. The server always binds only to `127.0.0.1:8766`.

Useful options:

- `.venv/bin/python -m orbit` — same as `./run.sh`.
- `ORBIT_NO_BROWSER=1 .venv/bin/python -m orbit` — run the server only, no window or browser. Then open `http://127.0.0.1:8766/` yourself.
- `ORBIT_HOME=/some/folder .venv/bin/python -m orbit` — use a different data folder (useful for testing).

## First steps

1. On first start you can press **Try a demo machine**. The demo machine runs as a local subprocess on this Mac: secrets, data, files, scripts, terminal and snapshots work. It has no GPU and no desktop.
2. To add your own Linux machine, press **＋ New machine → SSH Linux machine**. Enter host, port, user and either a key file or a password. **Test connection** checks SSH before you create it.
3. To rent a GPU, open **Settings**, paste your RunPod API key and press **Save and test**. Then press **＋ New machine → RunPod GPU**.

### RunPod: key, cost, Stop and Delete

- Get the API key at `runpod.io → Settings → API Keys → Create key`. Orbit encrypts and stores it on this laptop. It also generates an SSH key pair for pods and adds the public key to each pod it creates.
- Prices are shown before you create a pod, and the Create button stays disabled until you tick the acknowledgement. **Any available** uses the lowest current price. Live prices come from RunPod when available, otherwise Orbit shows approximate prices and says so.
- RunPod bills your own RunPod account by the second while the pod exists. The cost strip shows an estimate: hourly rate, elapsed time and cost so far. It is an estimate, not your RunPod invoice.
- **Stop** stops the pod's compute billing. The container disk stays and is still billed by RunPod.
- **Delete** removes the pod from Orbit and deletes it on RunPod. Its disk and files are erased and billing for it stops. Orbit asks twice because this cannot be undone.
- If Orbit is closed, or you disconnect your RunPod key, a running pod keeps billing on RunPod. Stop or delete it at RunPod yourself.

### SSH machines

- Orbit connects to SSH machines with `asyncssh` using your key file or password. Passwords are stored encrypted for that machine only.
- Orbit copies its one-file agent (`agent/orbit_agent.py`) to the machine and starts it on `127.0.0.1` there. All desktop, terminal, file, script and monitoring traffic is carried over your SSH connection; no extra port is opened on the machine and no tunnel is created on your Mac.
- The remote user needs `python3` and `python3-venv`. On first start the agent creates a private virtual environment in `~/.orbit/venv` on the machine and installs its Python packages there. That first start needs network access to PyPI.
- Installing the desktop, Ollama or Blender needs `root` or passwordless `sudo`. Orbit checks for passwordless `sudo` first and prints a clear error if it is missing. You can add a sudoers rule for your user, for example `youruser ALL=(ALL) NOPASSWD:ALL`, or connect as root.
- Stopping an SSH machine stops Orbit's agent on the machine, not the Linux computer.

### Desktop and apps

Each Linux machine has a **Desktop** tab. Press **Install desktop** the first time. Orbit installs XFCE4, TigerVNC and noVNC with `apt`, starts a virtual display, and shows it inside the tab through the SSH connection. The install streams its log and usually takes a couple of minutes.

- Supported resolutions: 1280×720, 1600×900 and 1920×1080. Changing the resolution restarts the desktop.
- The VNC password is generated on the machine, kept there in a mode-600 file under `~/.orbit` so the desktop still works after Orbit or the agent reconnects, and is not stored in Orbit's database. The desktop listens only on loopback inside the machine.
- The **Apps** tab installs Desktop, Ollama, LM Studio, Blender and ComfyUI and streams the installer output. Ollama has no GUI; use it in a terminal. ComfyUI runs its own web interface on port 8188 inside the machine.
- **Limits:** desktops are supported on Ubuntu/Debian only. Blender's viewport uses software OpenGL (Mesa); Cycles can render on the GPU. App installers download large files from the internet and may fail if the machine has no route to those sites. LM Studio is a desktop app and its AppImage may need `--no-sandbox` (Orbit's launcher already passes it). There is no audio, USB or webcam passthrough.

### Secrets

The **Secrets** page stores keys such as `HF_TOKEN` encrypted at rest on this laptop. Values are never returned by the API after saving; the table shows a masked value only. Secrets can be attached to all machines, specific machines, or groups.

- A machine receives its secrets as process environment variables, because the agent writes them to a private env file that is sourced by the desktop session and new terminals.
- **After changing a secret, restart the machine or press Push secrets** so it gets the new value. The Overview tab shows the keys the machine is expected to have and the keys it actually has.
- Logs and job output are masked with known secret values before they are stored or sent to the browser.
- To change which machines get a secret, use the ⋯ menu → **Change machines**. **Edit value** keeps the existing machines.

### Data

The **Data** page keeps copies of files and folders from this laptop in Orbit's library. Add data with **＋ Add data**, choose files or a folder, or drag and drop onto the drop zone. Give the item a name; attaching it to a machine copies it into that machine's work folder under `inputs/<name>` and shows it on the desktop as **Inputs**.

- Inputs are read-only inside the machine. You can download a file, save it to the library, or attach it to another machine from the Files tab.
- Attaching copies changed files to running machines. On SSH machines, changed files are copied when you restart the machine.
- Deleting a data item removes Orbit's library copy and detaches it. Files already copied onto a machine are not deleted from that machine.
- Only local files and folders are supported. Orbit does not download from URLs and does not mount Google Drive.

### Notebooks

The **Notebooks** page has two tabs:

- **Kaggle runs.** Connect Kaggle in **Settings** by choosing a `kaggle.json` token from `kaggle.com → your avatar → Settings → API → Create New Token`. Orbit stores the credentials encrypted on this laptop and passes them to the official Kaggle CLI only through a subprocess environment; the key is not shown again. Press **＋ New Kaggle run**, choose a saved script, a title and an accelerator, and Orbit builds a private notebook, pushes it with the Kaggle CLI, checks status every 15 seconds, and downloads outputs when the run completes. **Open on Kaggle** and **Stop on Kaggle** use your browser via Orbit's external-link whitelist; stopping a session happens on Kaggle's own page. Outputs can be downloaded or saved to the Data library. Kaggle runs consume your Kaggle account's GPU quota. The Kaggle API metadata enables or disables a GPU; the accelerator label is recorded with the run, and Kaggle assigns the actual GPU and quota. Orbit does not import Kaggle Datasets or Models, publish notebooks, or sign in to Kaggle in a browser.
- **Colab links.** Save links to notebooks on Google Drive, then open them in your default browser, copy them or delete them. Orbit only stores the link. It does not sign in to Google, mount Drive, start, stop or watch Colab notebooks.

### Other machine tabs

- **Overview:** live GPU/CPU/RAM/disk/uptime cards, details, warnings with Retry, secrets expected vs live, attached data, quick actions and the boot log.
- **Terminal:** a full interactive terminal per tab (xterm.js), with reconnect, clear (⌘K) and font size controls. ⌘T opens the terminal; ⌘K opens the command palette from anywhere else.
- **Files:** folder tree and file list for the work folder. Upload with the picker or drag and drop, download (also saved to `exports/` on this laptop), preview or edit text, preview images, rename, delete, save to the library, or attach to a machine. `inputs/` is read-only.
- **Scripts:** a library of Python scripts saved on this laptop. Scripts are copied into `work/scripts/` before a run, can take arguments, run as background jobs with live output, and can be stopped. The last run output is remembered in the browser per script. Upload `.py` files and rename by double-clicking a script name.
- **Monitor:** live GPU, CPU and RAM sparklines, RAM/disk bars, top processes with Kill, and a `pip install …` form with streamed output.
- **Snapshots:** save the work folder on this laptop, restore it, download it as an archive or delete it. Restoring replaces files with the same names in the work folder. `inputs/` is not restored over.
- **Logs:** machine events, newest first, already masked. **Copy diagnostics** copies the last 50 lines.

## Storage and removal

Everything Orbit keeps on your Mac lives in:

```
~/Library/Application Support/Orbit/
  orbit.db        SQLite database (machines, secrets metadata, data index, runs, Colab links)
  library/        copies of Data items
  snapshots/      machine snapshots
  exports/        files downloaded from machines
  notebooks/      Kaggle run output folders
  logs/           Orbit logs
  ssh/            Orbit's SSH key pair and per-machine SSH config
  kaggle/         encrypted kaggle.json (mode 600)
  secret.key      encryption key file, when the macOS Keychain is not used
```

The folder is mode `700`. Secrets and account keys are encrypted with Fernet. When the optional `keyring` module and macOS Keychain are available, Orbit keeps the encryption key in Keychain; otherwise it writes `secret.key` with mode `600` inside the Orbit folder.

To remove Orbit, stop it and delete `~/Library/Application Support/Orbit/`. That removes Orbit's machine list, library, snapshots, logs and credentials from this laptop. It does not delete RunPod pods, Kaggle notebooks, Colab notebooks, or files on your own SSH machines. Delete RunPod pods on RunPod (or before removing Orbit) so they stop billing.

## Adding providers and extending Orbit

Providers live in `orbit/providers/`. Each provider implements the small interface in `base.py`: create a machine, start it, stop it, delete it and report status and cost. `demo.py` runs a local agent subprocess, `ssh.py` uses the SSH link and agent, and `runpod.py` uses RunPod's REST API plus SSH. To add a provider, implement that interface, register it in `providers/__init__.py`, add its fields to the create/validate paths in `orbit/main.py`, and add a card and form branch in `orbit/static/app.js`. The frontend and machine lifecycle (`orbit/machines.py`) stay the same.

The remote agent is a single file, `agent/orbit_agent.py`, with no third-party imports at startup beyond the standard library. It installs its own dependencies on first run (`aiohttp`, `ptyprocess`, `psutil`, `requests`) into `~/.orbit/venv` and exposes a token-protected API on loopback only.

## Tests

```sh
.venv/bin/python -m pytest
```

The test suite uses temporary folders, a local demo agent, fake SSH/proxy servers and mocked HTTP calls for RunPod and the Kaggle CLI, so it does not need network access or real credentials. One live SSH test is skipped unless `ORBIT_TEST_SSH=1` is set. Real RunPod keys, a real SSH Linux machine and a real `kaggle.json` are not available in automated tests; those paths need a quick manual check with your own accounts.

## Out of scope

Orbit deliberately does not do these:

- Public tunnels, port forwarding to the internet, or exposing a machine or desktop beyond loopback.
- Browser automation, signing in to websites, scraping, or bypassing captchas.
- Downloading Data from URLs; Data comes from files and folders on this laptop.
- Importing Kaggle Datasets or Models, publishing notebooks, or controlling Kaggle beyond the official CLI/API and opening links.
- Google Drive mounts, starting or controlling Colab notebooks.
- Idle timers, fake activity or anything that keeps a GPU machine billing in the background.
- Windows or macOS desktops, VMs, Docker/Kubernetes management, multi-user accounts or cloud hosting for Orbit.
- Xcode, Electron, or a browser extension. The UI is plain HTML, CSS and JavaScript served locally, with vendored xterm.js.
