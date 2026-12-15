// Machine tabs: Overview, Logs, Snapshots and Apps. Work tabs live in tabs_work.js.
import { api, esc, fmt, date, duration, money, modal, ask, toast, spark, followJob, sleep, refreshState, notifyDesktop, copyText } from './ui.js'
import { mountDesktop } from './desktop.js'
import { mountTerminal, mountFiles, mountScripts, mountMonitor } from './tabs_work.js'

export function mount(tab, m, root, go) {
  const cleanups = []
  const on = (target, type, fn, opts) => { target.addEventListener(type, fn, opts); cleanups.push(() => target.removeEventListener(type, fn, opts)) }
  const ctx = { m, root, go, on, cleanups }
  let extra = null
  try {
    if (tab === 'overview') mountOverview(ctx)
    else if (tab === 'desktop') extra = mountDesktop(m, root, go, on)
    else if (tab === 'terminal') extra = mountTerminal(ctx)
    else if (tab === 'files') extra = mountFiles(ctx)
    else if (tab === 'scripts') extra = mountScripts(ctx)
    else if (tab === 'apps') extra = mountApps(ctx)
    else if (tab === 'monitor') extra = mountMonitor(ctx)
    else if (tab === 'snapshots') mountSnapshots(ctx)
    else if (tab === 'logs') mountLogs(ctx)
    else root.innerHTML = '<div class="card"><p class="muted">Unknown tab.</p></div>'
  } catch (e) {
    console.error(e)
    root.innerHTML = `<div class="card"><p class="bad-text">Could not open this tab: ${esc(e.message)}</p></div>`
  }
  return () => {
    if (typeof extra === 'function') { try { extra() } catch (e) {} }
    for (const fn of cleanups.reverse()) { try { fn() } catch (e) {} }
  }
}

// ------------------------------------------------------------------ Overview
function mountOverview({ m, root, go, on, cleanups }) {
  let machine = m, sys = null, expectedKeys = [], latency = null, alive = true
  cleanups.push(() => { alive = false })
  root.innerHTML = `<div class="tab-pane" id="overview-pane">
    <div id="ov-warnings"></div>
    <div class="grid four stat-cards">
      <div class="card stat" id="ov-gpu"></div><div class="card stat" id="ov-cpu"></div><div class="card stat" id="ov-disk"></div><div class="card stat" id="ov-uptime"></div>
    </div>
    <div class="overview-grid">
      <div class="card"><h3>Details</h3><div id="ov-details" class="kv-list"></div><div class="notice" id="ov-notice"></div></div>
      <div class="card"><div class="spread"><h3 id="ov-secrets-title">Secrets: 0</h3><button class="btn small" id="ov-push-secrets">Push secrets</button></div><div id="ov-secret-chips" class="chip-row"></div><p class="muted tiny">New secrets need a restart or Push.</p></div>
      <div class="card"><div class="spread"><h3 id="ov-data-title">Data</h3><button class="btn small" id="ov-push-data">Sync now</button></div><div id="ov-data-list"></div></div>
    </div>
    <div class="card"><h3>Quick actions</h3><div class="btn-row">
      <button class="btn" data-quick="open-desktop">Open desktop</button><button class="btn" data-quick="open-terminal">Open terminal</button>
      <button class="btn" data-quick="new-script">New script</button><button class="btn" data-quick="save-snapshot">Save snapshot</button>
    </div></div>
    <div class="card"><div class="spread"><h3>Boot log</h3><span class="muted tiny" id="ov-boot-status"></span></div><pre class="boot-log" id="ov-boot-log">Loading…</pre></div>
  </div>`
  const q = sel => root.querySelector(sel)

  function renderStats() {
    const gpuCard = q('#ov-gpu'), cpuCard = q('#ov-cpu'), diskCard = q('#ov-disk'), upCard = q('#ov-uptime')
    const gpu = sys?.gpu?.[0]
    if (machine.provider === 'demo') {
      gpuCard.innerHTML = `<div class="stat-label">GPU</div><div class="stat-value">No GPU (demo)</div><div class="stat-sub muted">The demo machine runs on this laptop.</div>`
    } else if (gpu) {
      const pct = Math.min(100, Math.max(0, Number(gpu.util_percent) || 0))
      gpuCard.innerHTML = `<div class="stat-label">GPU</div><div class="stat-value gpu-text">${Math.round(pct)}%</div><div class="stat-sub">${esc(gpu.name || machine.gpu_name || 'GPU')}</div>
        <div class="bar"><span class="bar-fill gpu-fill" style="width:${pct}%"></span></div>
        <div class="stat-sub muted mono">VRAM ${(gpu.mem_used_mb / 1024).toFixed(1)} / ${(gpu.mem_total_mb / 1024).toFixed(1)} GB · ${Math.round(gpu.temp_c || 0)}°C · ${Math.round(gpu.power_w || 0)} W</div>`
    } else {
      const name = machine.gpu_name || machine.accelerator
      gpuCard.innerHTML = `<div class="stat-label">GPU</div><div class="stat-value">${esc(sys ? 'No GPU' : (name || 'Waiting…'))}</div><div class="stat-sub muted">${sys ? 'No NVIDIA GPU is visible on this machine.' : 'Waiting for the machine to answer.'}</div>`
    }
    if (sys) {
      const ramPct = sys.ram_total_mb ? sys.ram_used_mb / sys.ram_total_mb * 100 : 0
      const diskPct = sys.disk_total_gb ? sys.disk_used_gb / sys.disk_total_gb * 100 : 0
      cpuCard.innerHTML = `<div class="stat-label">CPU and RAM</div><div class="stat-value">${Math.round(sys.cpu_percent || 0)}%</div><div class="stat-sub">${sys.cores} cores · ${(sys.ram_used_mb / 1024).toFixed(1)} / ${(sys.ram_total_mb / 1024).toFixed(1)} GB RAM</div><div class="bar"><span class="bar-fill ok-fill" style="width:${ramPct}%"></span></div>`
      diskCard.innerHTML = `<div class="stat-label">Disk</div><div class="stat-value">${Number(sys.disk_used_gb).toFixed(1)} <span class="unit">/ ${Number(sys.disk_total_gb).toFixed(1)} GB</span></div><div class="stat-sub muted">${(sys.disk_total_gb - sys.disk_used_gb).toFixed(1)} GB free</div><div class="bar"><span class="bar-fill" style="width:${diskPct}%"></span></div>`
      upCard.innerHTML = `<div class="stat-label">Uptime</div><div class="stat-value">${duration(sys.uptime_s)}</div><div class="stat-sub muted">${esc(sys.hostname || '')} · ${esc(sys.os || 'Linux')}</div>`
    } else {
      cpuCard.innerHTML = `<div class="stat-label">CPU and RAM</div><div class="stat-value">—</div><div class="stat-sub muted">Waiting for the machine…</div>`
      diskCard.innerHTML = `<div class="stat-label">Disk</div><div class="stat-value">—</div><div class="stat-sub muted">Waiting for the machine…</div>`
      upCard.innerHTML = `<div class="stat-label">Uptime</div><div class="stat-value">—</div><div class="stat-sub muted">${esc(machine.work_dir || '')}</div>`
    }
  }

  function renderDetails() {
    const meta = machine.meta || {}
    let host = ''
    if (machine.provider === 'ssh') host = `${meta.ssh_user ? meta.ssh_user + '@' : ''}${meta.ssh_host || ''}${meta.ssh_port && meta.ssh_port !== 22 ? ':' + meta.ssh_port : ''}`
    else if (machine.provider === 'runpod') host = `pod ${machine.provider_ref || '—'}${meta.ssh_host ? ' · ' + meta.ssh_host : ''}`
    else host = 'Local subprocess on this laptop'
    const latencyText = latency !== null ? `${latency} ms` : (sys ? '—' : 'Waiting')
    q('#ov-details').innerHTML = `<div><span>Provider</span><b>${esc(machine.provider)}</b></div>
      <div><span>${machine.provider === 'runpod' ? 'Pod' : 'Host'}</span><code>${esc(host || '—')}</code></div>
      <div><span>Hostname</span><b>${esc(sys?.hostname || '—')}</b></div>
      <div><span>Work folder</span><code>${esc(machine.work_dir || sys?.work_dir || '—')}</code></div>
      <div><span>Latency</span><b class="mono">${esc(latencyText)}</b></div>
      <div><span>Group</span><b>${esc(machine.grp || 'Default')}</b></div>`
    const notices = []
    if (machine.provider === 'runpod') notices.push('Anything outside the work folder is lost only if the machine itself is deleted.')
    else if (machine.provider === 'ssh') notices.push('This is your Linux machine. Orbit uses SSH only.')
    else notices.push('This demo machine runs on your Mac. It has no desktop, but secrets, data and scripts work here.')
    if (sys && machine.provider !== 'demo' && sys.desktop && !sys.desktop.installed && !machine.accelerator) notices.push('Install the desktop from the Desktop tab.')
    q('#ov-notice').innerHTML = notices.map(n => `<div>${esc(n)}</div>`).join('')
  }

  function renderSecrets() {
    const live = sys?.secret_keys
    const keys = Array.isArray(live) ? live.slice().sort() : expectedKeys.slice().sort()
    q('#ov-secrets-title').textContent = `Secrets: ${keys.length}`
    q('#ov-secret-chips').innerHTML = keys.length ? keys.map(k => `<span class="chip mono">${esc(k)}</span>`).join('') : '<span class="muted">No secrets will be sent to this machine.</span>'
    const push = q('#ov-push-secrets'); push.disabled = !['ready', 'busy'].includes(machine.status)
  }

  function renderData() {
    const list = machine.attached_data || []
    const total = list.reduce((a, b) => a + Number(b.size_bytes || 0), 0)
    q('#ov-data-title').textContent = `Data${list.length ? ' · ' + fmt(total) : ''}`
    q('#ov-data-list').innerHTML = list.length ? list.map(d => `<div class="spread data-line"><span>▤ ${esc(d.name)}</span><span class="muted mono tiny">${fmt(d.size_bytes)} → inputs/${esc(d.dest)}</span></div>`).join('') : '<p class="muted">No data attached. Add files on the Data page, then attach them here.</p>'
    q('#ov-push-data').disabled = !['ready', 'busy'].includes(machine.status)
  }

  function renderWarnings() {
    const warns = machine.warnings || []
    const box = q('#ov-warnings')
    box.innerHTML = warns.map(w => `<div class="warn-banner"><span>⚠ <b>${w.kind === 'data' ? 'Data' : w.kind === 'secrets' ? 'Secrets' : 'Warning'}:</b> ${esc(w.text)}</span><button class="btn small" data-retry="${esc(w.kind)}">Retry</button></div>`).join('')
    box.querySelectorAll('[data-retry]').forEach(b => b.onclick = async () => {
      b.disabled = true
      try {
        if (b.dataset.retry === 'data') await api(`/api/machines/${m.id}/push-data`, {})
        else { await api(`/api/machines/${m.id}/push-secrets`, {}); await fetchSys() }
        toast(b.dataset.retry === 'data' ? 'Data synced' : 'Secrets sent')
        refreshState(); loadMachine(); loadEvents()
      } catch (e) { toast(e.message, 'bad'); refreshState(); loadMachine() }
    })
  }

  function renderAll() {
    if (!alive) return
    renderStats(); renderDetails(); renderSecrets(); renderData(); renderWarnings()
    const st = q('#ov-boot-status'); if (st) st.textContent = machine.status_text || ''
  }

  async function fetchSys() {
    if (!['ready', 'busy'].includes(machine.status)) { renderStats(); return }
    const t0 = performance.now()
    try {
      const own = api(`/api/machines/${m.id}/sys`).catch(() => null)
      const data = await own
      if (!alive) return
      if (data) { sys = data; latency = Math.max(1, Math.round(performance.now() - t0)) }
      renderAll()
    } catch (e) { renderAll() }
  }

  async function loadMachine() {
    try {
      machine = await api(`/api/machines/${m.id}`)
      if (!alive) return
      renderAll()
      if (['ready', 'busy'].includes(machine.status) && !sys) fetchSys()
    } catch (e) { renderAll() }
  }

  async function loadEvents() {
    try {
      const rows = await api(`/api/events?machine_id=${encodeURIComponent(m.id)}&limit=150`)
      const pre = q('#ov-boot-log'); if (!pre) return
      pre.textContent = rows.slice(-200).map(lineText).join('\n') || 'No events yet.'
      scrollBoot()
    } catch (e) { /* keep the log quiet */ }
  }

  function lineText(e) {
    const ts = new Date((e.ts || 0) * 1000).toLocaleTimeString([], { hour12: false })
    return `[${ts}] ${String(e.kind || 'log').padEnd(12)} ${e.text || ''}`
  }

  function appendBoot(e) {
    const pre = q('#ov-boot-log'); if (!pre) return
    if (pre.textContent === 'Loading…' || pre.textContent === 'No events yet.') pre.textContent = ''
    const lines = pre.textContent ? pre.textContent.split('\n') : []
    const line = lineText(e)
    if (lines[lines.length - 1] !== line) lines.push(line)
    pre.textContent = lines.slice(-250).join('\n')
    scrollBoot()
  }

  function scrollBoot() {
    const pre = q('#ov-boot-log')
    if (pre && ['starting', 'booting'].includes(machine.status)) pre.scrollTop = pre.scrollHeight
  }

  q('#ov-push-secrets').onclick = async () => {
    const b = q('#ov-push-secrets'); b.disabled = true
    try { await api(`/api/machines/${m.id}/push-secrets`, {}); toast('Secrets sent'); refreshState(); await fetchSys(); loadMachine() }
    catch (e) { toast(e.message, 'bad'); refreshState(); loadMachine() }
  }
  q('#ov-push-data').onclick = async () => {
    const b = q('#ov-push-data'); b.disabled = true
    try { await api(`/api/machines/${m.id}/push-data`, {}); toast('Data synced'); refreshState(); loadMachine(); loadEvents() }
    catch (e) { toast(e.message, 'bad'); refreshState(); loadMachine() }
  }
  q('[data-quick="open-desktop"]').onclick = () => go('desktop')
  q('[data-quick="open-terminal"]').onclick = () => go('terminal')
  q('[data-quick="new-script"]').onclick = () => { go('scripts'); setTimeout(() => window.dispatchEvent(new Event('orbit:new-script')), 80) }
  q('[data-quick="save-snapshot"]').onclick = () => { go('snapshots'); setTimeout(() => window.dispatchEvent(new Event('orbit:new-snapshot')), 80) }

  on(window, 'orbit:event', e => {
    const ev = e.detail
    if (ev.machine_id !== m.id) return
    if (['state'].includes(ev.kind)) { if (ev.kind === 'state') { loadMachine() } return }
    if (ev.text !== undefined && ev.kind !== 'cost') appendBoot(ev)
    if (ev.kind === 'input_progress') { if (q('#ov-boot-status')) q('#ov-boot-status').textContent = ev.text; return }
    if (['ready', 'error', 'lost', 'warning', 'data', 'secrets'].includes(ev.kind) || ev.kind === 'status') {
      const prev = machine.status
      loadMachine()
      if (ev.kind === 'ready' || (prev !== 'ready' && ['ready', 'busy'].includes(ev.status))) { fetchSys(); loadEvents() }
    }
  })
  on(window, 'orbit:sys', e => {
    if (e.detail.mid !== m.id) return
    sys = e.detail.info; latency = e.detail.ms
    if (machine.status === 'ready') renderAll()
  })

  renderAll(); loadEvents(); loadMachine()
  expectedKeys = []
  api('/api/secrets').then(list => {
    if (!alive) return
    expectedKeys = (list || []).filter(s => s.scope?.all || (s.scope?.groups || []).includes(machine.grp) || (s.scope?.machine_ids || []).includes(m.id)).map(s => s.key)
    renderSecrets()
  }).catch(() => {})
}

// ------------------------------------------------------------------ Logs
function mountLogs({ m, root, on, cleanups }) {
  let rows = [], refreshTimer = null
  root.innerHTML = `<div class="tab-pane"><div class="spread"><div><h3>Logs</h3><p class="muted">Events for this machine, newest first. Secret values are already masked.</p></div><div class="btn-row"><button class="btn" id="logs-refresh">Refresh</button><button class="btn primary" id="logs-copy">Copy diagnostics</button></div></div>
    <div class="card log-card"><div class="muted tiny" id="logs-count"></div><div class="log-lines" id="logs-lines">Loading…</div></div></div>`
  const linesBox = () => root.querySelector('#logs-lines')
  function render() {
    const box = linesBox(); if (!box) return
    root.querySelector('#logs-count').textContent = `${rows.length} events · newest first`
    box.innerHTML = rows.length ? rows.map(e => `<div class="log-line"><span class="log-ts">${esc(date(e.ts))}</span><span class="log-kind k-${esc(e.kind || 'log').replace(/[^a-z_]/g, '')}">${esc(e.kind || 'log')}</span><span class="log-text">${esc(e.text || '')}</span></div>`).join('') : '<span class="muted">No events yet.</span>'
  }
  async function load() {
    try { const all = await api(`/api/events?machine_id=${encodeURIComponent(m.id)}&limit=500`); rows = all.slice().reverse(); render() }
    catch (e) { linesBox().innerHTML = `<span class="bad-text">${esc(e.message)}</span>` }
  }
  root.querySelector('#logs-refresh').onclick = load
  root.querySelector('#logs-copy').onclick = () => {
    const last = rows.slice(0, 50).reverse()
    copyText(last.length ? last.map(e => `[${new Date((e.ts || 0) * 1000).toISOString()}] ${e.kind || 'log'}: ${e.text || ''}`).join('\n') : 'No events yet.')
  }
  on(window, 'orbit:event', e => {
    if (e.detail.machine_id !== m.id) return
    clearTimeout(refreshTimer); refreshTimer = setTimeout(load, 350)
  })
  cleanups.push(() => clearTimeout(refreshTimer))
  load()
}

// ------------------------------------------------------------------ Snapshots
function defaultSnapName(prefix) {
  const d = new Date(), p = n => String(n).padStart(2, '0')
  return `${prefix}-${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`
}

function mountSnapshots({ m, root, on }) {
  let rows = [], busy = false
  root.innerHTML = `<div class="tab-pane"><div class="spread"><div><h3>Snapshots</h3><p class="muted">Snapshots save the work folder from this machine on your laptop. Restoring replaces files with the same names in the work folder.</p></div><button class="btn primary" id="snap-new">Save snapshot</button></div>
    <div class="card hidden" id="snap-progress-card"><div class="spread"><span id="snap-progress-text">Saving snapshot…</span><span class="chip" id="snap-progress-chip">Working</span></div><div class="progress"><div class="progress-bar active" id="snap-bar" style="width:45%"></div></div></div>
    <div class="card" id="snap-list">Loading…</div></div>`
  const q = sel => root.querySelector(sel)
  function setBusy(value, text = '') {
    busy = value
    q('#snap-progress-card').classList.toggle('hidden', !value)
    if (text) q('#snap-progress-text').textContent = text
    q('#snap-new').disabled = value
    root.querySelectorAll('[data-snap]').forEach(b => b.disabled = value)
  }
  function render() {
    q('#snap-list').innerHTML = rows.length ? rows.map(s => `<div class="snapshot-row"><div><b>${esc(s.name)}</b><div class="muted tiny mono">${fmt(s.size_bytes)} · ${esc(date(s.created_at))}</div></div><div class="btn-row">
      <button class="btn small" data-snap="restore" data-id="${esc(s.id)}">Restore</button>
      <a class="btn small" href="/api/snapshots/${encodeURIComponent(s.id)}/download">Download</a>
      <button class="btn small danger" data-snap="delete" data-id="${esc(s.id)}">Delete</button></div></div>`).join('') : '<p class="muted">No snapshots yet. Save one before big changes so you can restore your work folder.</p>'
    root.querySelectorAll('[data-snap]').forEach(b => b.onclick = () => snapAction(b.dataset.snap, b.dataset.id))
  }
  async function load() {
    try { rows = await api(`/api/machines/${m.id}/snapshots`); render() }
    catch (e) { q('#snap-list').innerHTML = `<p class="bad-text">${esc(e.message)}</p>` }
  }
  function openSaveModal() {
    if (busy) { toast('Wait for the current snapshot task to finish.'); return }
    api('/api/settings').then(s => s.snapshot_prefix).catch(() => 'orbit-snapshot').then(prefix => {
      modal('Save snapshot', `<label>Snapshot name<input name="name" required value="${esc(defaultSnapName(prefix || 'orbit-snapshot'))}"></label><p class="muted tiny">Saves the work folder of ${esc(m.name)} on your laptop.</p>`, async fd => {
        const name = String(fd.get('name') || '').trim()
        if (!name) throw new Error('Enter a snapshot name.')
        createSnapshot(name)
      }, { saveText: 'Save snapshot' })
    })
  }
  async function createSnapshot(name) {
    setBusy(true, `Saving snapshot “${name}”…`)
    try {
      await api(`/api/machines/${m.id}/snapshot`, { name })
      toast('Snapshot saved'); await load()
    } catch (e) { toast(e.message, 'bad') }
    setBusy(false)
  }
  async function snapAction(action, id) {
    const snap = rows.find(s => s.id === id); if (!snap || busy) return
    if (action === 'delete') {
      if (!await ask('Delete snapshot', `Delete the snapshot “${esc(snap.name)}”? This removes the copy on this laptop. Files on the machine are not touched.`, 'Delete')) return
      try { await api(`/api/snapshots/${id}`, undefined, 'DELETE'); toast('Snapshot deleted'); await load() } catch (e) { toast(e.message, 'bad') }
    } else if (action === 'restore') {
      if (!await ask('Restore snapshot', 'This replaces files with the same names in the work folder.', 'Restore')) return
      setBusy(true, `Restoring “${snap.name}” into the work folder…`)
      try { await api(`/api/machines/${m.id}/snapshot/${id}/restore`, {}); toast('Snapshot restored'); refreshState() } catch (e) { toast(e.message, 'bad') }
      setBusy(false)
    }
  }
  q('#snap-new').onclick = openSaveModal
  on(window, 'orbit:new-snapshot', openSaveModal)
  load()
}

// ------------------------------------------------------------------ Apps
const APP_NOTES = {
  desktop: 'Installs XFCE, TigerVNC and noVNC so the Desktop tab works.',
  ollama: 'Ollama has no GUI. Use it in a terminal: ollama run qwen2.5:7b.',
  lmstudio: 'Downloads its runtime and models on first launch.',
  blender: 'Viewport uses software OpenGL. Cycles can render on the GPU.',
  comfyui: 'Starts on port 8188 inside the machine.',
}
const APP_OPEN_COMMANDS = {
  ollama: `xfce4-terminal -x bash -lc 'ollama run qwen2.5:7b'`,
  lmstudio: '~/Applications/LM-Studio.AppImage --no-sandbox',
  blender: '~/Applications/blender/blender',
  comfyui: 'cd ~/ComfyUI && python3 main.py --listen 127.0.0.1 --port 8188',
}

function mountApps({ m, root, go, on }) {
  let apps = [], desktopInfo = null, running = false, follow = null
  root.innerHTML = `<div class="tab-pane"><div class="spread"><div><h3>Apps</h3><p class="muted">One-click installers run on the machine and stream their output below. You can also install anything yourself inside the desktop.</p></div><button class="btn small" id="apps-refresh">Refresh</button></div>
    <div class="grid three" id="apps-grid"><div class="card"><p class="muted">Loading apps…</p></div></div>
    <div class="card job-panel"><div class="spread"><div><b>Installer output</b><div class="muted tiny" id="app-job-name">Run an installer to see its output here.</div></div><span class="chip" id="app-job-state">Idle</span></div><pre class="job-output" id="app-job-log">Installer output appears here.</pre></div></div>`
  const q = sel => root.querySelector(sel)
  function stateFor(app) {
    if (app.id === 'desktop') return desktopInfo?.installed ? (desktopInfo.running ? 'Running' : 'Installed') : 'Not installed'
    return app.installed ? 'Installed' : 'Not installed'
  }
  function render() {
    q('#apps-grid').innerHTML = apps.map(a => {
      const st = stateFor(a), installed = st !== 'Not installed'
      return `<div class="card app-card" data-app="${esc(a.id)}">
        <div class="spread"><div class="letter-icon">${esc((a.name || a.id)[0].toUpperCase())}</div><span class="chip ${installed ? 'ok-chip' : ''}">${esc(st)}</span></div>
        <h3>${esc(a.name)}</h3><p class="muted">${esc(a.description || '')}</p><p class="muted tiny">${esc(APP_NOTES[a.id] || '')}</p>
        <div class="spread"><span class="tiny muted mono">${esc(a.size_hint || '')}</span><div class="btn-row">
          ${installed ? `<button class="btn small primary" data-open-app="${esc(a.id)}">Open</button><button class="btn small" data-install-app="${esc(a.id)}" ${running ? 'disabled' : ''}>Reinstall</button>` : `<button class="btn small primary" data-install-app="${esc(a.id)}" ${running ? 'disabled' : ''}>Install</button>`}
        </div></div></div>`
    }).join('')
    root.querySelectorAll('[data-install-app]').forEach(b => b.onclick = () => installApp(b.dataset.installApp))
    root.querySelectorAll('[data-open-app]').forEach(b => b.onclick = () => openApp(b.dataset.openApp))
  }
  async function load() {
    try {
      const [list, info] = await Promise.all([api(`/api/machines/${m.id}/apps`), api(`/api/machines/${m.id}/desktop`).catch(() => null)])
      apps = list || []; desktopInfo = info; render()
    } catch (e) { q('#apps-grid').innerHTML = `<div class="card"><p class="bad-text">${esc(e.message)}</p></div>` }
  }
  async function openApp(id) {
    if (id === 'desktop') { go('desktop'); return }
    if (!desktopInfo?.running && id !== 'comfyui') { toast('Start the desktop first from the Desktop tab.', 'bad'); return }
    try { await api(`/api/machines/${m.id}/desktop/launch`, { cmd: APP_OPEN_COMMANDS[id] }); toast(`Opened ${apps.find(a => a.id === id)?.name || id} in the desktop`) }
    catch (e) { toast(e.message, 'bad') }
  }
  async function installApp(id) {
    if (follow || running) { toast('An installer is already running. Wait for it to finish.'); return }
    const app = apps.find(a => a.id === id); const name = app?.name || id
    running = true; render()
    const log = q('#app-job-log'), chip = q('#app-job-state'), label = q('#app-job-name')
    log.textContent = ''; chip.textContent = 'Starting…'; chip.className = 'chip warn-chip'; label.textContent = `Installing ${name}…`
    let lines = []
    try {
      const res = await api(`/api/machines/${m.id}/apps/${id}/install`, {})
      chip.textContent = 'Installing'; chip.className = 'chip warn-chip'
      follow = followJob(m.id, res.job_id, u => {
        if (u.fresh?.length) { lines.push(...u.fresh); log.textContent = lines.join('\n'); log.scrollTop = log.scrollHeight }
        if (u.running) { chip.textContent = `${name} · installing` }
      })
      const job = await follow.promise; follow = null
      const ok = job && job.exit_code === 0
      chip.textContent = ok ? 'Installed' : `Failed (exit ${job?.exit_code ?? '?'})`; chip.className = `chip ${ok ? 'ok-chip' : 'bad-chip'}`
      label.textContent = ok ? `${name} installed.` : `${name} did not install. Read the output above and try again.`
      toast(ok ? `${name} installed` : `${name} install failed`, ok ? '' : 'bad')
      notifyDesktop('Orbit job finished', `${name}: ${ok ? 'installed' : 'install failed'}`)
    } catch (e) {
      chip.textContent = 'Failed'; chip.className = 'chip bad-chip'; label.textContent = `${name} failed`
      log.textContent += (log.textContent ? '\n' : '') + e.message; toast(e.message, 'bad')
    }
    running = false
    try {
      const [list, info] = await Promise.all([api(`/api/machines/${m.id}/apps`), api(`/api/machines/${m.id}/desktop`).catch(() => null)])
      apps = list || []; desktopInfo = info
    } catch (e) {}
    render(); refreshState()
  }
  q('#apps-refresh').onclick = load
  load()
  return () => { if (follow) follow.stop() }
}
