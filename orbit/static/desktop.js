// Desktop tab: install XFCE + TigerVNC + noVNC through the agent, then show it in an iframe.
import { api, esc, toast, sleep, followJob } from './ui.js'

const GEOMETRIES = [['1280x720', '1280×720'], ['1600x900', '1600×900'], ['1920x1080', '1920×1080']]
const TIP = 'Right-click the desktop for a menu. A terminal is in the panel. Your data is in Inputs on the desktop. Install apps from the Apps tab, or install anything yourself like on a normal computer.'

export function mountDesktop(m, root, go, on) {
  let dead = false, info = null, hostname = m.name || 'machine', apps = [], jobFollow = null, timer = null, installing = false
  let iframe = null
  root.innerHTML = `<div class="desktop-tab"><div id="desktop-body"><div class="card"><p class="muted">Loading desktop…</p></div></div></div>`
  const body = () => root.querySelector('#desktop-body')

  function clearTimer() { if (timer) { clearTimeout(timer); timer = null } }

  async function load() {
    if (jobFollow) { jobFollow.stop(); jobFollow = null }
    clearTimer(); iframe = null; installing = false
    try {
      info = await api(`/api/machines/${m.id}/desktop`)
      render()
    } catch (e) {
      body().innerHTML = `<div class="desktop-empty centered card"><h3>Desktop is not available</h3><p class="bad-text">${esc(e.message)}</p><div class="btn-row"><button class="btn primary" id="desktop-retry">Retry</button></div></div>`
      const b = body().querySelector('#desktop-retry'); if (b) b.onclick = () => load()
      return
    }
    api(`/api/machines/${m.id}/sys`).then(s => { if (s?.hostname) { hostname = s.hostname; updateConnText() } }).catch(() => {})
    api(`/api/machines/${m.id}/apps`).then(a => { apps = a || []; if (info?.running) renderShortcuts() }).catch(() => {})
  }

  function render() {
    clearTimer(); iframe = null
    if (info?.demo) {
      body().innerHTML = `<div class="desktop-empty centered card"><div class="big-letter">D</div><h3>The demo machine has no desktop</h3><p class="muted">The demo machine runs on your Mac and has no desktop. Add a Linux machine to use this.</p><div class="btn-row"><button class="btn primary" id="add-linux-machine">Add a Linux machine</button></div></div>`
      body().querySelector('#add-linux-machine').onclick = () => window.dispatchEvent(new CustomEvent('orbit:new-machine', { detail: { provider: 'ssh' } }))
      return
    }
    if (!info?.installed) {
      body().innerHTML = `<div class="desktop-empty centered card"><div class="big-letter">D</div><h3>No desktop on this machine yet</h3><p class="muted">No desktop on this machine yet. Installing takes a couple of minutes and gives you a full Linux desktop in this tab.</p><div class="btn-row"><button class="btn primary" id="install-desktop">Install desktop</button></div></div>`
      body().querySelector('#install-desktop').onclick = install
      return
    }
    if (!info.running || !info.view_url) {
      body().innerHTML = `<div class="desktop-empty centered card"><div class="big-letter">D</div><h3>Desktop is installed</h3><p class="muted">${info.running ? 'The desktop is running, but Orbit has no view URL. Restart it to get a new session.' : 'Start the desktop to open it in this tab.'}</p><div class="btn-row"><button class="btn primary" id="start-desktop">Start desktop</button></div></div>`
      body().querySelector('#start-desktop').onclick = async () => {
        try { info = await api(`/api/machines/${m.id}/desktop/start`, { geometry: info.geometry || '1600x900' }); toast('Desktop started'); render() }
        catch (e) { toast(e.message, 'bad') }
      }
      return
    }
    renderRunning()
  }

  // ------------------------------------------------------------- install
  function showInstallShell() {
    body().innerHTML = `<div class="desktop-install card">
      <div class="spread"><div><h3>Installing the desktop</h3><p class="muted">XFCE4, TigerVNC and noVNC. This takes a couple of minutes and streams the output below.</p></div><button class="btn danger hidden" id="install-cancel">Cancel</button></div>
      <div class="progress" id="install-progress"><div class="progress-bar" id="install-bar" style="width:2%"></div></div>
      <div class="spread"><span class="muted tiny" id="install-step">Preparing…</span><span class="chip" id="install-chip">Installing</span></div>
      <pre class="job-output install-log" id="install-log"></pre>
      <div class="btn-row hidden" id="install-failed"><button class="btn primary" id="install-retry">Retry</button></div>
    </div>`
  }

  async function install() {
    if (installing) return
    installing = true; clearTimer(); iframe = null
    try {
      const res = await api(`/api/machines/${m.id}/desktop/install`, {})
      showInstallShell()
      body().querySelector('#install-retry').onclick = () => { if (!installing) install() }
      await followInstall(res.job_id)
    } catch (e) {
      installing = false
      failure(e.message, [])
    }
  }

  async function followInstall(jobId) {
    const lines = []
    const bar = () => root.querySelector('#install-bar'), log = () => root.querySelector('#install-log'), step = () => root.querySelector('#install-step'), chip = () => root.querySelector('#install-chip')
    if (step()) step().textContent = 'Running install commands…'
    jobFollow = followJob(m.id, jobId, u => {
      if (dead) return
      if (u.fresh?.length) {
        lines.push(...u.fresh)
        if (log()) { log().textContent = lines.join('\n'); log().scrollTop = log().scrollHeight }
      }
      if (bar()) {
        const pct = u.running ? Math.min(92, 4 + lines.length * 0.8) : 100
        bar().style.width = `${pct}%`
        bar().classList.toggle('active', !!u.running)
      }
      if (u.running && lines.length) {
        const last = lines[lines.length - 1]
        if (last && step()) step().textContent = last.slice(0, 120)
      }
    })
    const job = await jobFollow.promise
    jobFollow = null
    if (dead) return
    installing = false
    if (job && job.exit_code === 0) {
      if (chip()) { chip().textContent = 'Installed'; chip().className = 'chip ok-chip' }
      if (bar()) { bar().style.width = '100%'; bar().classList.remove('active') }
      toast('Desktop installed. Starting it…')
      try {
        info = await api(`/api/machines/${m.id}/desktop`)
        if (!info.installed) throw new Error('The installer finished, but Orbit cannot find the desktop files.')
        if (!info.running || !info.view_url) info = await api(`/api/machines/${m.id}/desktop/start`, { geometry: info.geometry || '1600x900' })
        render()
        toast('Desktop ready')
      } catch (e) { failure(e.message, lines.slice(-20), true) }
    } else {
      const code = job?.exit_code
      failure(code === undefined ? 'The installer stopped.' : `Install failed (exit code ${code}).`, lines.slice(-20), true)
    }
  }

  function failure(message, lines, retry = true) {
    const hasShell = !!root.querySelector('#install-log')
    if (!hasShell) {
      showInstallShell()
      const retryBtn = body().querySelector('#install-retry'); if (retryBtn) retryBtn.onclick = () => { if (!installing) install() }
    }
    const log = body().querySelector('#install-log'), chip = body().querySelector('#install-chip'), step = body().querySelector('#install-step'), bar = body().querySelector('#install-bar')
    if (log) log.textContent = (lines.length ? lines.join('\n') + '\n' : '') + message
    if (chip) { chip.textContent = 'Failed'; chip.className = 'chip bad-chip' }
    if (step) step.textContent = message
    if (bar) { bar().classList.remove('active'); bar().style.width = '100%'; bar().style.background = 'var(--bad)' }
    const box = body().querySelector('#install-failed'); if (box) box.classList.toggle('hidden', !retry)
  }

  // ------------------------------------------------------------- running view
  function shortcutsList() {
    const has = id => apps.some(a => a.id === id && a.installed)
    const list = [['Terminal', 'xfce4-terminal'], ['Files (Thunar)', 'thunar']]
    if (has('blender')) list.push(['Blender', '~/Applications/blender/blender || blender'])
    if (has('lmstudio')) list.push(['LM Studio', '~/Applications/LM-Studio.AppImage --no-sandbox'])
    if (has('ollama')) list.push(['Ollama terminal', `xfce4-terminal -x bash -lc 'ollama run qwen2.5:7b'`])
    return list
  }

  function renderShortcuts() {
    const box = root.querySelector('#shortcut-buttons')
    if (!box) return
    box.innerHTML = shortcutsList().map(([label, cmd]) => `<button class="btn small" data-launch="${esc(cmd)}">${esc(label)}</button>`).join('')
    box.querySelectorAll('[data-launch]').forEach(b => b.onclick = async () => {
      try { await api(`/api/machines/${m.id}/desktop/launch`, { cmd: b.dataset.launch }); toast(`${b.textContent} opened in the desktop`) }
      catch (e) { toast(e.message, 'bad') }
    })
  }

  function renderRunning() {
    clearTimer(); iframe = null
    const geometry = info.geometry || '1600x900'
    const tipSeen = localStorage.getItem('orbit.desktopTipDismissed') === '1'
    body().innerHTML = `<div class="desktop-running">
      ${tipSeen ? '' : `<div class="tip-strip" id="desktop-tip"><span>${esc(TIP)}</span><button class="icon" id="tip-close" aria-label="Dismiss tip">✕</button></div>`}
      <div class="desktop-wrap" id="desktop-wrap">
        <div class="desktop-toolbar">
          <button class="btn small" id="desktop-fullscreen">Fullscreen</button>
          <label class="tool-select">Fit <select id="desktop-fit"><option value="fit">Fit to width</option><option value="100">100%</option><option value="125">125%</option></select></label>
          <label class="tool-select">Resolution <select id="desktop-geometry">${GEOMETRIES.map(([v, l]) => `<option value="${v}" ${v === geometry ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
          <label class="tool-select hidden" id="quality-wrap">Quality <select id="desktop-quality"><option>Balanced</option><option>High</option><option>Low</option></select></label>
          <button class="btn small" id="desktop-clipboard">Clipboard</button>
          <button class="btn small" id="desktop-newtab">Open in new tab</button>
          <button class="btn small" id="desktop-restart">Restart desktop</button>
        </div>
        <div class="clip-panel hidden" id="clip-panel">
          <div class="clip-grid"><div><label>Send to remote clipboard<textarea id="clip-text" rows="2" placeholder="Text to paste inside the desktop"></textarea></label><button class="btn small primary" id="clip-send">Send to remote clipboard</button></div>
          <div><label>Remote clipboard<button class="btn small" id="clip-read">Read remote clipboard</button></label><p class="muted tiny">Select text in the desktop, press Ctrl+C, then Read here.</p><textarea id="clip-read-text" rows="2" placeholder="Remote clipboard text appears here"></textarea></div></div>
        </div>
        <div class="desktop-status"><span><i class="status-dot warn" id="desk-dot"></i><span id="desk-status-text"></span></span><span class="muted tiny">TigerVNC on 127.0.0.1 inside the machine · reached through SSH</span></div>
        <div class="desktop-viewport" id="desktop-viewport">
          <iframe id="desktop-frame" src="${esc(info.view_url)}" allow="fullscreen; clipboard-read; clipboard-write" title="Remote desktop on ${esc(m.name)}"></iframe>
          <div class="desktop-offline hidden" id="desktop-offline"><div class="card"><h3>Desktop disconnected</h3><p class="muted">The desktop did not answer in time.</p><button class="btn primary" id="reconnect-desktop">Reconnect</button></div></div>
        </div>
      </div>
      <details class="shortcuts"><summary>Shortcuts</summary><div class="shortcut-row" id="shortcut-buttons"></div></details>
    </div>`
    iframe = root.querySelector('#desktop-frame')
    let connected = false
    const dot = () => root.querySelector('#desk-dot'), stext = () => root.querySelector('#desk-status-text'), offline = () => root.querySelector('#desktop-offline')
    const text = () => connected ? `Connected to ${hostname} · Linux · ${geometry}` : `Connecting to ${hostname} · Linux · ${geometry}`
    window.__orbitDesktopConn = { get connected() { return connected }, text }
    if (stext()) stext().textContent = text()
    const onLoad = () => {
      if (dead || iframe !== root.querySelector('#desktop-frame')) return
      connected = true; clearTimer()
      if (dot()) dot().className = 'status-dot ok'
      if (stext()) stext().textContent = text()
      if (offline()) offline().classList.add('hidden')
    }
    iframe.addEventListener('load', onLoad)
    timer = setTimeout(() => {
      if (dead || connected) return
      if (dot()) dot().className = 'status-dot bad'
      if (stext()) stext().textContent = `Disconnected from ${hostname} · Linux · ${geometry}`
      if (offline()) offline().classList.remove('hidden')
      window.__orbitDesktopConn = { connected: false, text: () => `Disconnected from ${hostname} · Linux · ${geometry}` }
    }, 15000)
    updateConnText = () => { if (stext()) stext().textContent = text() }
    const tipClose = root.querySelector('#tip-close')
    if (tipClose) tipClose.onclick = () => { localStorage.setItem('orbit.desktopTipDismissed', '1'); root.querySelector('#desktop-tip')?.remove() }
    root.querySelector('#desktop-fullscreen').onclick = async () => {
      const wrap = root.querySelector('#desktop-wrap')
      try { if (document.fullscreenElement) await document.exitFullscreen(); else await wrap.requestFullscreen() }
      catch (e) { toast('Fullscreen is not available here.', 'bad') }
    }
    const fit = root.querySelector('#desktop-fit')
    const applyFit = () => {
      const frame = root.querySelector('#desktop-frame')
      if (!frame) return
      const [gw, gh] = geometry.split('x').map(Number)
      const mode = fit.value
      if (mode === 'fit') { frame.style.width = '100%'; frame.style.height = '100%' }
      else { const s = Number(mode) / 100; frame.style.width = `${Math.round(gw * s)}px`; frame.style.height = `${Math.round(gh * s)}px` }
    }
    fit.onchange = applyFit
    const geometrySelect = root.querySelector('#desktop-geometry')
    geometrySelect.onchange = () => restartDesktop(geometrySelect.value)
    const clip = root.querySelector('#clip-panel')
    root.querySelector('#desktop-clipboard').onclick = () => clip.classList.toggle('hidden')
    root.querySelector('#clip-send').onclick = async () => {
      try { await api(`/api/machines/${m.id}/desktop/clipboard`, { text: root.querySelector('#clip-text').value }); toast('Sent to the remote clipboard') }
      catch (e) { toast(e.message, 'bad') }
    }
    root.querySelector('#clip-read').onclick = async () => {
      try {
        const res = await api(`/api/machines/${m.id}/desktop/clipboard`)
        root.querySelector('#clip-read-text').value = res.text || ''
        if (!res.text) toast('The remote clipboard is empty. Select text there and press Ctrl+C first.')
        else toast('Read the remote clipboard')
      } catch (e) { toast(e.message, 'bad') }
    }
    root.querySelector('#desktop-newtab').onclick = () => {
      const w = window.open(info.view_url, '_blank', 'noopener')
      if (!w) toast('The browser blocked the new tab. Allow pop-ups for Orbit.', 'bad')
    }
    root.querySelector('#desktop-restart').onclick = () => restartDesktop(geometrySelect.value)
    root.querySelector('#reconnect-desktop').onclick = async () => {
      try {
        const fresh = await api(`/api/machines/${m.id}/desktop`)
        if (fresh.running && fresh.view_url) { info = fresh; renderRunning(); toast('Reconnecting…') }
        else { info = fresh; render(); toast('The desktop is not running. Start it again.') }
      } catch (e) { toast(e.message, 'bad') }
    }
    renderShortcuts()
  }
  let updateConnText = () => {}

  async function restartDesktop(geometry) {
    const overlay = root.querySelector('#desktop-viewport')
    if (overlay) overlay.insertAdjacentHTML('beforeend', '<div class="desktop-overlay" id="desktop-overlay"><div class="card"><p>Restarting desktop…</p><div class="progress"><div class="progress-bar active" style="width:60%"></div></div></div></div>')
    try {
      info = await api(`/api/machines/${m.id}/desktop/start`, { geometry })
      clearTimer(); toast('Desktop restarted'); renderRunning()
    } catch (e) {
      root.querySelector('#desktop-overlay')?.remove()
      toast(e.message, 'bad')
    }
  }

  on(window, 'orbit:install-desktop', () => {
    if (dead || installing) return
    if (info?.demo) { toast('The demo machine has no desktop.', 'bad'); return }
    if (info?.installed && info?.running) { toast('The desktop is already installed.'); return }
    install()
  })
  on(window, 'orbit:sys', e => {
    if (e.detail.mid !== m.id || !e.detail.info?.hostname) return
    hostname = e.detail.info.hostname
    updateConnText()
  })
  load()

  return () => {
    dead = true; clearTimer(); if (jobFollow) jobFollow.stop(); iframe = null
    delete window.__orbitDesktopConn
  }
}
