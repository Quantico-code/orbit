// Orbit dashboard shell: rail, machine header, tabs, views, dialogs and live events.
import {
  api, esc, fmt, date, duration, shortTime, money, toast, modal, ask, closeModal, navigate,
  refreshState, notifyDesktop, copyText, spark, gpuLabel, statusClass, statusLabel, sleep,
} from './ui.js'
import { data as dataPage, secrets as secretsPage, addSecret, addData } from './library.js'
import { notebooks, newKaggleRun } from './notebooks.js'
import { mount as mountTab } from './tabs.js'

const TABS = [
  ['overview', 'Overview'], ['desktop', 'Desktop'], ['terminal', 'Terminal'], ['files', 'Files'],
  ['scripts', 'Scripts'], ['apps', 'Apps'], ['monitor', 'Monitor'], ['snapshots', 'Snapshots'], ['logs', 'Logs'],
]
const RUNNING = ['ready', 'busy']
const ACTIVE = ['starting', 'booting', 'ready', 'busy']
const state = {
  machines: [], status: null, dataItems: [], secrets: [], counts: { data: 0, secrets: 0 },
  sys: {}, latency: {}, offline: {}, sparks: {}, newMachines: new Set(), settings: null,
}
let current = { view: 'home', id: null, tab: 'overview' }
let tabCleanup = null
let socket = null
let loaded = false
const $ = sel => document.querySelector(sel)
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)]
const getCurrent = () => state.machines.find(m => m.id === current.id)
const isRunning = m => ['ready', 'busy'].includes(m.status)
const isActive = m => ['starting', 'booting', 'ready', 'busy'].includes(m.status)

async function refreshAllData() {
  try {
    const [machines, status, data, secrets] = await Promise.all([api('/api/machines'), api('/api/status'), api('/api/data'), api('/api/secrets')])
    state.machines = machines
    state.status = status
    state.dataItems = data.items || []
    state.counts.data = state.dataItems.length
    state.secrets = secrets || []
    state.counts.secrets = state.secrets.length
    loaded = true
    for (const id of [...state.newMachines]) {
      const m = state.machines.find(x => x.id === id)
      if (m && m.status === 'ready') handleReady(id)
      else if (m && ['error', 'stopped'].includes(m.status)) state.newMachines.delete(id)
      else if (!m) state.newMachines.delete(id)
    }
  } catch (e) {
    if (!loaded) toast(e.message, 'bad')
  }
}

function providerTag(m) { return `<span class="tag tag-${m.provider}">${esc(m.provider)}</span>` }

function renderRail() {
  const a = state.status?.accounts || {}
  const groups = {}
  for (const m of state.machines) (groups[m.grp || 'Default'] ||= []).push(m)
  let machinesHtml = ''
  if (!state.machines.length) machinesHtml = '<div class="rail-empty">No machines yet.</div>'
  for (const [group, list] of Object.entries(groups)) {
    machinesHtml += `<div class="group-title">${esc(group)}</div>` + list.map(m => {
      const active = current.view === 'machine' && current.id === m.id
      const costLine = m.provider === 'runpod' && m.cost ? `${money(m.cost.hourly)}/hr · ${shortTime(m.cost.seconds)}` : ''
      const cpu = m.provider === 'demo' ? 'No GPU (demo)' : gpuLabel(m)
      return `<button class="machine-row ${active ? 'active' : ''}" data-machine="${esc(m.id)}">
        <span class="status-dot ${statusClass(m.status)} ${['booting', 'starting'].includes(m.status) ? 'pulse' : ''}" title="${esc(statusLabel(m.status))}"></span>
        <span class="machine-row-main">
          <span class="machine-row-top"><span class="machine-row-name">${esc(m.name)}</span>${providerTag(m)}</span>
          <span class="machine-row-meta"><span class="gpu-pill ${m.provider === 'demo' || (!m.gpu_name && !m.accelerator) ? 'none' : ''}">${esc(cpu)}</span></span>
          ${costLine ? `<span class="rail-cost mono">${esc(costLine)}</span>` : ''}
        </span>
        ${m.status === 'ready' ? `<canvas class="spark" data-spark="${esc(m.id)}" aria-hidden="true"></canvas>` : ''}
      </button>`
    }).join('')
  }
  const running = state.machines.filter(m => m.provider === 'runpod' && ['booting', 'ready', 'busy'].includes(m.status))
  const hourly = running.reduce((sum, m) => sum + Number(m.cost?.hourly || 0), 0)
  const kg = a.kaggle || {}, rp = a.runpod || {}
  const kgClass = kg.connected ? 'ok' : 'mute'
  const rpClass = rp.connected ? 'ok' : (rp.status === 'error' ? 'bad' : 'mute')
  rail.innerHTML = `
    <div class="brand" data-nav="home" role="button" tabindex="0"><span class="brand-ring"></span><span>Orbit</span></div>
    <div class="rail-machines">${machinesHtml}</div>
    <div class="rail-divider"></div>
    <nav class="rail-nav">
      <button class="nav-row ${current.view === 'notebooks' ? 'active' : ''}" data-nav="notebooks"><span class="nav-ico">▤</span><span>Notebooks</span>${state.status?.notebook_runs_active ? `<span class="badge">${state.status.notebook_runs_active}</span>` : ''}</button>
      <button class="nav-row ${current.view === 'data' ? 'active' : ''}" data-nav="data"><span class="nav-ico">▣</span><span>Data</span>${state.counts.data ? `<span class="badge">${state.counts.data}</span>` : ''}</button>
      <button class="nav-row ${current.view === 'secrets' ? 'active' : ''}" data-nav="secrets"><span class="nav-ico">✱</span><span>Secrets</span>${state.counts.secrets ? `<span class="badge">${state.counts.secrets}</span>` : ''}</button>
      <button class="nav-row ${current.view === 'settings' ? 'active' : ''}" data-nav="settings"><span class="nav-ico">⚙</span><span>Settings</span></button>
    </nav>
    <div class="rail-bottom">
      <div class="rail-usage"><div class="spread"><span class="muted">Running: <b class="mono">${money(hourly)}/hr</b></span><span class="tiny muted">RunPod estimate</span></div></div>
      <div class="account-dots">
        <button class="account-dot" data-nav="settings" title="Kaggle account"><i class="status-dot ${kgClass}"></i>Kaggle</button>
        <button class="account-dot" data-nav="settings" title="RunPod account"><i class="status-dot ${rpClass}"></i>RunPod</button>
      </div>
      <button class="btn primary wide-btn" id="rail-new-machine">＋ New machine</button>
    </div>`
  rail.querySelectorAll('[data-machine]').forEach(el => el.addEventListener('click', () => navigate({ view: 'machine', id: el.dataset.machine })))
  rail.querySelectorAll('[data-nav]').forEach(el => {
    const go = () => navigate(el.dataset.nav === 'home' ? { view: 'home' } : { view: el.dataset.nav })
    el.addEventListener('click', go)
    el.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go() } })
  })
  $('#rail-new-machine').addEventListener('click', () => openNewMachine())
  for (const m of state.machines) redrawSpark(m.id)
}

function redrawSpark(mid) {
  document.querySelectorAll(`[data-spark="${mid}"]`).forEach(c => spark(c, state.sparks[mid], '#58A6FF'))
}

// ------------------------------------------------------------------ events socket
function connectEvents() {
  try {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
    socket = new WebSocket(`${proto}//${location.host}/ws/events`)
  } catch (e) { return setTimeout(connectEvents, 2500) }
  socket.onmessage = ev => {
    let e
    try { e = JSON.parse(ev.data) } catch (err) { return }
    if (e.kind === 'ping') return
    handleEvent(e)
  }
  socket.onclose = () => { socket = null; setTimeout(() => { connectEvents(); if (loaded) refresh().catch(() => {}) }, 2000) }
  socket.onerror = () => { try { socket.close() } catch (e) {} }
}

function handleEvent(e) {
  const m = state.machines.find(x => x.id === e.machine_id)
  const before = m ? m.status : null
  if (m) {
    if (e.kind === 'input_progress') m.status_text = e.text
    else if (e.kind === 'cost' && e.cost) m.cost = e.cost
    else if (e.kind === 'ready') { m.status = 'ready'; m.status_text = null }
    else if (['status', 'error', 'lost'].includes(e.kind)) { if (e.status) m.status = e.status; else if (e.kind === 'error') m.status = 'error'; else if (e.kind === 'lost') m.status = 'lost'; if (e.text) m.status_text = e.text }
    else if (e.kind === 'state' && e.status) { m.status = e.status; if (e.status === 'ready' || e.status === 'stopped') m.status_text = null }
    else if (e.kind === 'data' || e.kind === 'secrets' || e.kind === 'warning') { /* shown in boot log */ }
  }
  window.dispatchEvent(new CustomEvent('orbit:event', { detail: e }))
  if (!m) return
  if (e.kind === 'cost') {
    renderRail(); if (current.view === 'machine' && current.id === m.id) updateCostStrip(m)
    return
  }
  if (e.kind === 'input_progress') {
    if (current.view === 'machine' && current.id === m.id) updateStatusChip(m)
    return
  }
  if (e.kind === 'ready') {
    refresh().then(() => {
      if (current.view === 'machine' && current.id === m.id) renderHeader(getCurrent())
    }).catch(() => {})
    if (state.newMachines.has(m.id)) handleReady(m.id)
    else if (document.hidden) notifyDesktop('Machine ready', `${m.name} is ready.`)
    return
  }
  if (e.kind === 'error' || e.kind === 'lost') {
    renderRail()
    if (current.view === 'machine' && current.id === m.id) renderHeader(getCurrent())
    if (e.kind === 'error' && m.provider === 'runpod' && !document.hidden) toast(`${m.name}: ${e.text || 'error'}`, 'bad')
    return
  }
  if (e.kind === 'status' || e.kind === 'state') {
    renderRail()
    if (current.view === 'machine' && current.id === m.id) {
      if (before !== m.status) renderHeader(getCurrent()); else updateStatusChip(m)
    }
  }
}

function handleReady(id) {
  state.newMachines.delete(id)
  const m = state.machines.find(x => x.id === id)
  if (!m) return
  if (document.hidden) notifyDesktop('Machine ready', `${m.name} is ready.`)
  if (m.provider === 'demo') { toast('Machine ready'); return }
  const canSwitch = current.view === 'machine' && current.id === id && current.tab === 'overview' && !activeModalOpen() && !document.hidden && !document.activeElement?.matches('input, textarea, select')
  if (canSwitch) { toast('Machine ready — open the desktop'); goTab('desktop') }
  else { toast('Machine ready — open the desktop') }
}

function activeModalOpen() { return !!document.querySelector('.overlay') }

// ------------------------------------------------------------------ home / welcome
function renderHome() {
  cleanupTab()
  const accounts = state.status?.accounts || {}
  const noAccounts = !accounts.kaggle?.connected && !accounts.runpod?.connected
  if (!state.machines.length && noAccounts) {
    main.innerHTML = `<section class="welcome">
      <div class="welcome-ring"><span></span></div>
      <h1>Orbit</h1>
      <p class="welcome-line">Run Linux GPU machines like they are your own computer.</p>
      <button class="btn primary big" id="try-demo">Try a demo machine</button>
      <div class="welcome-links"><button class="link" id="welcome-runpod">Add a RunPod GPU machine</button><span class="muted">·</span><button class="link" id="welcome-ssh">Add an SSH machine</button></div>
      <p class="muted tiny welcome-foot">A demo machine runs here on your laptop. No account and no GPU needed.</p>
    </section>`
    $('#try-demo').onclick = tryDemo
    $('#welcome-runpod').onclick = () => openNewMachine('runpod')
    $('#welcome-ssh').onclick = () => openNewMachine('ssh')
    return
  }
  if (!state.machines.length) {
    main.innerHTML = `<section class="page"><div class="page-head"><div><h1>Machines</h1><p class="muted">Your Linux machines appear here. Add one to start.</p></div><button class="btn primary" id="home-new">＋ New machine</button></div>
      <div class="grid three">
        <button class="card quick-card" data-quick="demo"><h3>Demo machine</h3><p class="muted">Try secrets, data and scripts here on this laptop. No desktop.</p></button>
        <button class="card quick-card" data-quick="runpod"><h3>RunPod GPU</h3><p class="muted">Rent a GPU by the hour. Price shown before you create it.</p></button>
        <button class="card quick-card" data-quick="ssh"><h3>SSH Linux machine</h3><p class="muted">Your own Linux PC or server over SSH.</p></button>
      </div></section>`
    $('#home-new').onclick = () => openNewMachine()
    $$('[data-quick]').forEach(el => el.onclick = () => openNewMachine(el.dataset.quick))
    return
  }
  main.innerHTML = `<section class="page"><div class="page-head"><div><h1>Machines</h1><p class="muted">Choose a machine to open its desktop, terminal and files.</p></div><button class="btn primary" id="home-new">＋ New machine</button></div>
    <div class="grid three">${state.machines.map(m => `<button class="card machine-card" data-open="${esc(m.id)}">
      <div class="spread"><span class="status-chip ${statusClass(m.status)}"><i class="dot"></i>${esc(statusLabel(m.status))}</span>${providerTag(m)}</div>
      <h3>${esc(m.name)}</h3><p class="muted">${esc(gpuLabel(m))}</p>
      ${m.provider === 'runpod' && m.cost ? `<p class="mono tiny muted">${money(m.cost.hourly)}/hr · ${shortTime(m.cost.seconds)} (estimated)</p>` : ''}
    </button>`).join('')}</div></section>`
  $('#home-new').onclick = () => openNewMachine()
  $$('[data-open]').forEach(el => el.onclick = () => navigate({ view: 'machine', id: el.dataset.open }))
}

async function tryDemo() {
  try {
    const m = await api('/api/machines', { provider: 'demo', name: 'Demo machine' })
    state.newMachines.add(m.id)
    await refreshAllData()
    navigate({ view: 'machine', id: m.id, tab: 'overview' })
    toast('Starting the demo machine…')
  } catch (e) { toast(e.message, 'bad') }
}

// ------------------------------------------------------------------ machine page
function cleanupTab() {
  if (tabCleanup) { try { tabCleanup() } catch (e) {} tabCleanup = null }
}

function openMachine(id, tab) {
  cleanupTab()
  let m = state.machines.find(x => x.id === id)
  if (!m) { refresh().then(() => { if (state.machines.find(x => x.id === id)) openMachine(id, tab); else navigate({ view: 'home' }) }); return }
  const saved = localStorage.getItem(`orbit.tab.${id}`) || 'overview'
  current = { view: 'machine', id, tab: tab || (TABS.some(t => t[0] === saved) ? saved : 'overview') }
  localStorage.setItem('orbit.selected', id)
  renderMachinePage()
  renderRail()
}

function renderMachinePage() {
  const m = getCurrent()
  if (!m) { navigate({ view: 'home' }); return }
  main.innerHTML = `<div class="machine-page">
    <div id="machine-head"></div>
    <div class="machine-tabs" id="machine-tabs" role="tablist">${TABS.map(([id, label]) => `<button class="tab ${current.tab === id ? 'active' : ''}" role="tab" data-tab="${id}">${label}</button>`).join('')}</div>
    <div id="tab-root" class="tab-root"></div></div>`
  renderHeader(m)
  $$('#machine-tabs [data-tab]').forEach(b => b.onclick = () => goTab(b.dataset.tab))
  mountTabArea()
}

function renderHeader(m) {
  if (!m) return
  const box = $('#machine-head')
  if (!box) return
  const running = isRunning(m), active = isActive(m)
  const lat = state.latency[m.id], off = state.offline[m.id]
  const ping = lat !== undefined && lat !== null ? `Live · ${lat} ms` : off ? 'No answer' : (m.status === 'ready' ? 'Checking…' : statusLabel(m.status))
  const pingCls = lat !== undefined && lat !== null ? 'ok' : off ? 'bad' : 'mute'
  const sys = state.sys[m.id]
  const cost = m.cost || { hourly: 0, seconds: 0, total: 0 }
  box.innerHTML = `<div class="machine-header">
    <div class="machine-title-row">
      <button class="icon back" data-act="back" aria-label="Back" title="Back">‹</button>
      <div class="machine-title"><h1 data-act="rename" title="Click to rename">${esc(m.name)}</h1><div class="machine-sub">${providerTag(m)} <span class="muted">${esc(m.grp || 'Default')}</span></div></div>
      <span class="status-chip ${statusClass(m.status)}" id="header-status"><i class="dot"></i>${esc(statusLabel(m.status))}</span>
      <span class="chip gpu-chip">${esc(gpuLabel(m))}</span>
      <span class="muted mono tiny" id="uptime-chip">${sys ? 'up ' + duration(sys.uptime_s) : ''}</span>
      <span class="spacer"></span>
      <span class="ping-badge" id="ping-badge"><i class="status-dot ${pingCls}"></i>${esc(ping)}</span>
      <div class="header-actions">
        ${running || active ? '' : '<button class="btn primary" data-act="start">Start</button>'}
        ${m.provider !== 'runpod' && (running || active) ? `<button class="btn" data-act="restart">Restart</button><button class="btn" data-act="stop">Stop</button>` : ''}
        ${m.provider === 'runpod' && running ? '<button class="btn" data-act="restart">Restart</button>' : ''}
        <button class="btn danger" data-act="delete" title="Delete machine">Delete</button>
      </div>
    </div>
    ${m.provider === 'runpod' ? `<div class="cost-strip"><span id="cost-text" class="mono">${esc(costLine(m))}</span>${m.status !== 'stopped' ? '<button class="btn" data-act="stop">Stop</button>' : ''}</div>` : ''}
  </div>`
  box.querySelectorAll('[data-act]').forEach(el => el.addEventListener('click', () => machineAction(m.id, el.dataset.act)))
  if (m.status_text) { const sub = box.querySelector('.machine-sub'); if (sub) sub.insertAdjacentHTML('beforeend', `<span class="status-text">${esc(m.status_text)}</span>`) }
}

function costLine(m) {
  const c = m.cost || { hourly: 0, seconds: 0, total: 0 }
  const suffix = isActive(m) ? 'Press Stop when you are done.' : m.status === 'stopped' ? 'Stopped. Compute billing is off; the disk stays.' : 'Orbit is not connected. Delete the pod to stop charges.'
  return `Runs about ${money(c.hourly)}/hr · ${duration(c.seconds)} · about ${money(c.total)} so far (estimated). ${suffix}`
}

function updateCostStrip(m) {
  const el = $('#cost-text')
  if (el && m) el.textContent = costLine(m)
}

function updateStatusChip(m) {
  const chip = $('#header-status')
  if (chip && m) { chip.className = `status-chip ${statusClass(m.status)}`; chip.innerHTML = `<i class="dot"></i>${esc(statusLabel(m.status))}` }
}

function mountTabArea() {
  cleanupTab()
  const root = $('#tab-root'), m = getCurrent()
  if (!root || !m) return
  try {
    tabCleanup = mountTab(current.tab, m, root, goTab) || (() => {})
  } catch (e) {
    console.error(e)
    root.innerHTML = `<div class="card"><p class="bad-text">Could not open this tab: ${esc(e.message)}</p></div>`
  }
}

function goTab(tab) {
  if (!TABS.some(t => t[0] === tab)) tab = 'overview'
  current.tab = tab
  localStorage.setItem(`orbit.tab.${current.id}`, tab)
  $$('#machine-tabs [data-tab]').forEach(b => b.classList.toggle('active', b.dataset.tab === tab))
  mountTabArea()
}

function ensureMachinePage() {
  if (current.view !== 'machine') return
  if (!$('#tab-root')) renderMachinePage()
}

async function machineAction(mid, act) {
  const m = state.machines.find(x => x.id === mid)
  if (!m) return
  if (act === 'back') { navigate({ view: 'home' }); return }
  if (act === 'rename') {
    modal('Rename machine', `<label>Name<input name="name" required value="${esc(m.name)}"></label>`, async fd => {
      await api(`/api/machines/${mid}`, { name: fd.get('name') }, 'PATCH')
      await refresh(); if (current.view === 'machine' && current.id === mid) renderHeader(getCurrent()); toast('Machine renamed')
    })
    return
  }
  if (act === 'delete') {
    if (m.provider === 'runpod') {
      if (!await ask('Delete pod', 'Remove this RunPod machine from Orbit?', 'Continue', { danger: true })) return
      const ok = await ask('Delete pod', `Delete pod ${esc(m.name)}? Its disk and files are erased. You will not be billed for it again.`, 'Delete pod', { danger: true })
      if (!ok) return
    } else {
      const ok = await ask('Delete machine', 'Remove this machine from Orbit? Files on the machine are not touched.', 'Delete', { danger: true })
      if (!ok) return
    }
    try {
      toast(m.provider === 'runpod' ? 'Deleting pod…' : 'Deleting machine…')
      await api(`/api/machines/${mid}`, undefined, 'DELETE')
      state.newMachines.delete(mid); state.sparks[mid] = undefined
      await refresh(); cleanupTab(); current = { view: 'home', id: null, tab: 'overview' }; localStorage.removeItem('orbit.selected'); renderHome(); renderRail()
      toast(m.provider === 'runpod' ? 'Pod deleted' : 'Machine removed')
    } catch (e) { toast(e.message, 'bad') }
    return
  }
  try {
    if (act === 'start') {
      await api(`/api/machines/${mid}/start`, {})
      toast('Starting machine…')
    } else if (act === 'stop') {
      await api(`/api/machines/${mid}/stop`, {})
      toast(m.provider === 'runpod' ? 'Pod stopped. Compute billing is off.' : 'Machine stopped')
    } else if (act === 'restart') {
      await api(`/api/machines/${mid}/restart`, {})
      toast('Restarting machine…')
    }
    await refresh()
    if (current.view === 'machine' && current.id === mid) {
      renderHeader(getCurrent())
      if ((act === 'start' || act === 'restart') && current.tab === 'overview') mountTabArea()
    }
  } catch (e) { toast(e.message, 'bad'); refresh().catch(() => {}) }
}

// ------------------------------------------------------------------ system polling / header live info
async function pollSys() {
  const targets = state.machines.filter(m => m.status === 'ready')
  await Promise.allSettled(targets.map(async m => {
    const t0 = performance.now()
    try {
      const info = await api(`/api/machines/${m.id}/sys`)
      const ms = Math.max(1, Math.round(performance.now() - t0))
      state.sys[m.id] = info
      state.latency[m.id] = ms
      state.offline[m.id] = false
      const vals = state.sparks[m.id] || []
      const gpu = info.gpu?.[0]
      vals.push(Number(gpu ? gpu.util_percent : (info.cpu_percent || 0)))
      state.sparks[m.id] = vals.slice(-24)
      if (current.view === 'machine' && current.id === m.id) updateHeaderDynamic(m.id, info, ms)
      redrawSpark(m.id)
      window.dispatchEvent(new CustomEvent('orbit:sys', { detail: { mid: m.id, info, ms } }))
    } catch (e) {
      state.offline[m.id] = true; state.latency[m.id] = null
      redrawSpark(m.id)
      if (current.view === 'machine' && current.id === m.id) updateHeaderDynamic(m.id, state.sys[m.id], null)
    }
  }))
}

function updateHeaderDynamic(mid, info, ms) {
  if (current.view !== 'machine' || current.id !== mid) return
  const badge = $('#ping-badge')
  if (badge) {
    const ok = ms !== null && ms !== undefined
    badge.innerHTML = `<i class="status-dot ${ok ? 'ok' : 'bad'}"></i>${ok ? `Live · ${ms} ms` : 'No answer'}`
  }
  const up = $('#uptime-chip')
  if (up && info) up.textContent = 'up ' + duration(info.uptime_s)
}

// ------------------------------------------------------------------ new machine dialog
const FALLBACK_GPUS = [
  { id: 'NVIDIA GeForce RTX 4090', name: 'RTX 4090', price: 0.34 }, { id: 'NVIDIA RTX A5000', name: 'RTX A5000', price: 0.16 },
  { id: 'NVIDIA L4', name: 'L4', price: 0.20 }, { id: 'NVIDIA A40', name: 'A40', price: 0.20 },
  { id: 'NVIDIA L40S', name: 'L40S', price: 0.44 }, { id: 'NVIDIA A100 80GB PCIe', name: 'A100 80GB PCIe', price: 1.19 },
]

async function pickPath(kind) {
  try { return (await api('/api/pick-file', { kind })).path }
  catch (e) {
    if (e.message === 'No file chosen.') return null
    const p = window.prompt('Type the full path on this laptop:', kind === 'kaggle' ? '~/Downloads/kaggle.json' : '~/.ssh/id_ed25519')
    return p ? p.trim() : null
  }
}

function openNewMachine(initialProvider = 'demo') {
  let provider = initialProvider
  const defaultGroup = state.settings?.default_group || 'Default'
  const items = state.dataItems || []
  const body = `
    <div class="provider-cards">
      <button type="button" class="provider-card" data-provider="demo"><b>Demo machine</b><span>Local demo on this laptop. No desktop.</span></button>
      <button type="button" class="provider-card" data-provider="ssh"><b>SSH Linux machine</b><span>Your own Linux PC or server.</span></button>
      <button type="button" class="provider-card" data-provider="runpod"><b>RunPod GPU</b><span>Rented GPU. Price shown before Create.</span></button>
    </div>
    <div id="provider-form"></div>
    <div class="form-section"><h4>Data</h4><div id="data-checks" class="check-list">${items.length ? items.map(it => `<label class="check-row"><input type="checkbox" name="data_id" value="${esc(it.id)}"> <span>${it.kind === 'folder' ? '▣' : '▤'} ${esc(it.name)}</span><span class="muted mono tiny">${fmt(it.size_bytes)}</span></label>`).join('') : '<span class="muted">No data in the library yet.</span>'}</div><div class="muted tiny" id="data-total">Total data: 0 B</div></div>
    <div class="form-section"><h4>Secrets</h4><div id="secret-preview" class="chip-row"></div><div class="muted tiny">These existing secrets will be sent when the machine starts. Change them on the Secrets page.</div></div>`
  const form = modal('New machine', body, async (fd) => {
    const name = String(fd.get('name') || '').trim()
    const payload = { provider, name, group: String(fd.get('group') || 'Default').trim() || 'Default', data_ids: fd.getAll('data_id') }
    if (provider === 'ssh') {
      const auth = form.querySelector('[name=auth]:checked')?.value || 'key'
      payload.host = String(fd.get('host') || '').trim(); payload.port = Number(fd.get('port') || 22); payload.user = String(fd.get('user') || '').trim(); payload.auth = auth
      if (auth === 'key') payload.key_file = String(fd.get('key_file') || '~/.ssh/id_ed25519').trim()
      else payload.password = String(fd.get('password') || '')
    } else if (provider === 'runpod') {
      const sel = form.querySelector('[name=gpu_id]')
      payload.gpu_id = sel.value; payload.disk_gb = Number(fd.get('disk_gb') || 40); payload.price_hourly = Number(sel.selectedOptions[0].dataset.price || 0)
      payload.price_ack = !!form.querySelector('[name=price_ack]')?.checked
      if (!payload.price_ack) throw new Error('Tick the box to confirm the hourly price before creating the pod.')
    }
    let m
    try { m = await api('/api/machines', payload) }
    catch (e) { throw e }
    state.newMachines.add(m.id)
    await refresh()
    navigate({ view: 'machine', id: m.id, tab: 'overview' })
    toast(`${m.name} is starting…`)
  }, { wide: true, saveText: 'Create', sticky: true, onOpen: f => wireNewMachine(f) })

  function renderForm() {
    const box = form.querySelector('#provider-form')
    $$('.provider-card', form).forEach(c => c.classList.toggle('active', c.dataset.provider === provider))
    if (provider === 'demo') {
      box.innerHTML = `<div class="form-grid"><label>Name<input name="name" required value="Demo machine"></label><label>Group<input name="group" value="${esc(defaultGroup)}"></label></div><p class="muted tiny">Runs on this laptop as a local subprocess. Secrets, data and scripts work. Desktop is disabled on the demo machine.</p>`
    } else if (provider === 'ssh') {
      box.innerHTML = `<div class="form-grid"><label>Name<input name="name" required placeholder="My Linux PC"></label><label>Group<input name="group" value="${esc(defaultGroup)}"></label>
        <label>Host<input name="host" required placeholder="192.168.1.20 or pc.example.com"></label><label>Port<input name="port" type="number" min="1" max="65535" value="22"></label>
        <label>User<input name="user" required placeholder="lucas"></label></div>
        <div class="auth-row"><span class="label">Authentication</span>
          <label class="inline"><input type="radio" name="auth" value="key" checked onchange="this.form.querySelector('.ssh-key-row').classList.remove('hidden');this.form.querySelector('.ssh-pass-row').classList.add('hidden')"> Key file</label>
          <label class="inline"><input type="radio" name="auth" value="password" onchange="this.form.querySelector('.ssh-key-row').classList.add('hidden');this.form.querySelector('.ssh-pass-row').classList.remove('hidden')"> Password</label>
        </div>
        <div class="ssh-key-row form-grid"><label class="span2">Key file<input name="key_file" value="~/.ssh/id_ed25519"></label><div class="align-end"><button type="button" class="btn" id="pick-key">Choose file…</button></div></div>
        <div class="ssh-pass-row form-grid hidden"><label class="span2">Password<input name="password" type="password" autocomplete="new-password" placeholder="Saved encrypted for this machine only"></label></div>
        <div class="notice">Requires Ubuntu or Debian based Linux, <b>python3</b> installed, and root or passwordless sudo for installing the desktop and apps.</div>
        <div class="test-row"><button type="button" class="btn" id="test-ssh">Test connection</button><span id="test-result" class="muted"></span></div>`
      form.querySelector('#pick-key').onclick = async () => {
        const p = await pickPath('key')
        if (p) form.querySelector('[name=key_file]').value = p
      }
      form.querySelector('#test-ssh').onclick = async () => {
        const res = form.querySelector('#test-result'), btn = form.querySelector('#test-ssh')
        const auth = form.querySelector('[name=auth]:checked')?.value || 'key'
        const payload = { host: form.querySelector('[name=host]').value.trim(), port: Number(form.querySelector('[name=port]').value || 22), user: form.querySelector('[name=user]').value.trim(), auth }
        if (auth === 'key') payload.key_file = form.querySelector('[name=key_file]').value.trim()
        else payload.password = form.querySelector('[name=password]').value
        btn.disabled = true; res.className = 'muted'; res.textContent = 'Testing connection…'
        try {
          const out = await api('/api/machines/test-connection', payload)
          res.className = out.ok ? 'ok-text' : 'bad-text'; res.textContent = out.message || (out.ok ? 'Connection works.' : 'Connection failed.')
        } catch (e) { res.className = 'bad-text'; res.textContent = e.message }
        btn.disabled = false
      }
    } else {
      box.innerHTML = `<div class="form-grid"><label>Name<input name="name" required placeholder="GPU box"></label><label>Group<input name="group" value="${esc(defaultGroup)}"></label>
        <label class="span2">GPU<select name="gpu_id"></select></label><label>Container disk GB<input name="disk_gb" type="number" min="20" max="200" value="40" required></label></div>
        <div class="price-line" id="price-line">Loading RunPod GPU prices…</div>
        <label class="inline ack-row"><input type="checkbox" name="price_ack"> <span id="ack-text"></span></label>
        <p class="muted tiny">RunPod bills your own RunPod account by the second while the pod exists. Container disk is billed even when stopped. Orbit shows an estimate.</p>`
      const sel = form.querySelector('[name=gpu_id]')
      let live = false, anyPrice = 0.16, gpus = FALLBACK_GPUS.slice()
      const priceFor = () => sel.value === 'any' ? anyPrice : Number(sel.selectedOptions[0]?.dataset.price || 0)
      const refreshPrice = () => {
        const p = priceFor(), label = sel.selectedOptions[0]?.textContent || 'the GPU'
        form.querySelector('#price-line').innerHTML = `About <b>$${p.toFixed(2)} per hour</b> for ${esc(label)}.${live ? ' Live price from RunPod.' : ' Approximate price; live prices are unavailable.'}`
        form.querySelector('#ack-text').textContent = `I understand this pod costs about $${p.toFixed(2)} per hour while it runs`
        if (!form.querySelector('[name=price_ack]').checked) form.querySelector('[type=submit]').disabled = true
      }
      function fill() {
        sel.innerHTML = gpus.map(g => `<option value="${esc(g.id)}" data-price="${g.price}">${esc(g.name)} — about $${Number(g.price).toFixed(2)}/hr</option>`).join('') + `<option value="any" data-price="${anyPrice}">Any available — from about $${anyPrice.toFixed(2)}/hr</option>`
        sel.value = gpus[0].id; refreshPrice()
      }
      fill()
      sel.onchange = () => { form.querySelector('[name=price_ack]').checked = false; refreshPrice() }
      form.querySelector('[name=price_ack]').onchange = e => { form.querySelector('[type=submit]').disabled = !e.target.checked }
      api('/api/runpod/gpus').then(res => {
        if (!form.isConnected || !form.querySelector('[name=gpu_id]')) return
        if (res.gpus?.length) { live = !!res.live; gpus = res.gpus; anyPrice = res.any_price ?? Math.min(...gpus.map(g => g.price));       const keep = sel.value; fill(); if ([...sel.options].some(o => o.value === keep)) sel.value = keep; refreshPrice() }
      }).catch(() => {})
    }
    const submit = form.querySelector('[type=submit]')
    if (submit && provider !== 'runpod') submit.disabled = false
    updateSecrets()

  }
  function updateSecrets() {
    const group = String(form.querySelector('[name=group]')?.value || '').trim() || 'Default'
    const keys = (state.secrets || []).filter(s => s.scope?.all || (s.scope?.groups || []).includes(group)).map(s => s.key)
    form.querySelector('#secret-preview').innerHTML = keys.length ? keys.map(k => `<span class="chip mono">${esc(k)}</span>`).join('') : '<span class="muted">No secrets will be sent.</span>'
    if (!state.secrets?.some(s => s.scope?.all || (s.scope?.groups || []).includes(group))) { /* keys scoped to a specific machine do not apply to a new machine */ }
  }
  function wireNewMachine(f) {
    f.querySelectorAll('.provider-card').forEach(c => c.onclick = () => { provider = c.dataset.provider; renderForm() })
    f.querySelector('#data-checks').addEventListener('change', () => {
      let total = 0
      f.querySelectorAll('[name=data_id]:checked').forEach(c => { total += Number(state.dataItems.find(i => i.id === c.value)?.size_bytes || 0) })
      f.querySelector('#data-total').textContent = `Total data: ${fmt(total)}` + (total > 2e9 ? ' · Large copy; this can take a while.' : '')
    })
    f.addEventListener('input', e => { if (e.target.name === 'group') updateSecrets() })
    renderForm()
  }
}

// ------------------------------------------------------------------ command palette & shortcuts
function openPalette() {
  const actions = [
    { id: 'new-machine', label: 'New machine', hint: 'Demo, SSH or RunPod', run: () => openNewMachine() },
    { id: 'open-desktop', label: 'Open desktop', hint: 'Current machine', run: () => { if (current.view === 'machine') goTab('desktop'); else toast('Open a machine first.') } },
    { id: 'install-desktop', label: 'Install desktop', hint: 'On the current machine', run: () => { if (current.view === 'machine') { goTab('desktop'); setTimeout(() => window.dispatchEvent(new Event('orbit:install-desktop')), 80) } else toast('Open a Linux machine first.') } },
    { id: 'save-snapshot', label: 'Save snapshot', hint: 'Work folder of the current machine', run: () => { if (current.view === 'machine') { goTab('snapshots'); setTimeout(() => window.dispatchEvent(new Event('orbit:new-snapshot')), 80) } else toast('Open a machine first.') } },
    { id: 'new-script', label: 'New script', hint: 'Run on the current machine', run: () => { if (current.view === 'machine') { goTab('scripts'); setTimeout(() => window.dispatchEvent(new Event('orbit:new-script')), 80) } else toast('Open a machine first.') } },
    { id: 'add-secret', label: 'Add secret', hint: 'Encrypted on this laptop', run: () => addSecret() },
    { id: 'add-data', label: 'Add data', hint: 'File or folder from this laptop', run: () => addData() },
    { id: 'new-kaggle', label: 'New Kaggle run', hint: 'Notebooks', run: () => newKaggleRun() },
  ]
  const html = `<input id="palette-filter" placeholder="Type a command…" autocomplete="off"><div class="palette-list">${actions.map((a, i) => `<button type="button" class="palette-item" data-i="${i}"><span>${esc(a.label)}</span><span class="muted tiny">${esc(a.hint)}</span></button>`).join('')}</div>`
  const form = modal('Command palette', html, async () => true, {
    hideSave: true, cancelText: 'Close', onOpen: f => {
      const input = f.querySelector('#palette-filter')
      const items = [...f.querySelectorAll('.palette-item')]
      const choose = i => { const a = actions[i]; if (!a) return; closeModal(); a.run() }
      input.oninput = () => { const q = input.value.toLowerCase(); items.forEach(el => { el.classList.toggle('hidden', !actions[Number(el.dataset.i)].label.toLowerCase().includes(q)) }) }
      input.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); const vis = items.find(el => !el.classList.contains('hidden')); if (vis) choose(Number(vis.dataset.i)) } }
      items.forEach(el => el.onclick = () => choose(Number(el.dataset.i)))
      input.focus()
    },
  })
  return form
}

function setupShortcuts() {
  document.addEventListener('keydown', e => {
    const meta = e.metaKey || e.ctrlKey
    if (meta && e.key.toLowerCase() === 'k') { e.preventDefault(); openPalette(); return }
    if (meta && e.key.toLowerCase() === 't') {
      e.preventDefault()
      if (current.view === 'machine') {
        if (current.tab !== 'terminal') { goTab('terminal'); setTimeout(() => window.dispatchEvent(new Event('orbit:focus-terminal')), 80) }
        else window.dispatchEvent(new Event('orbit:focus-terminal'))
      }
      return
    }
    if (e.key === 'Escape' && activeModalOpen()) { e.preventDefault(); closeModal() }
  })
}

// ------------------------------------------------------------------ settings view
async function showSettings() {
  cleanupTab()
  current = { view: 'settings', id: null, tab: 'overview' }
  renderRail()
  main.innerHTML = '<div class="page"><h1>Settings</h1><p class="muted">Loading…</p></div>'
  try {
    const [settings, status] = await Promise.all([api('/api/settings'), api('/api/status')])
    state.settings = settings; state.status = status
  } catch (e) { toast(e.message, 'bad') }
  renderSettings()
  renderRail()
}

function renderSettings() {
  if (current.view !== 'settings') return
  const s = state.settings || {}, accounts = state.status?.accounts || {}
  const kg = accounts.kaggle || {}, rp = accounts.runpod || {}
  const rpState = rp.connected ? '<span class="ok-text">Connected</span>' : rp.status === 'error' ? `<span class="bad-text">${esc(rp.error || 'RunPod rejected the key.')}</span>` : '<span class="muted">Not connected</span>'
  main.innerHTML = `<div class="page settings-page" id="settings-view">
    <div class="page-head"><div><h1>Settings</h1><p class="muted">Accounts, storage and defaults. Everything stays in your own accounts and on this laptop.</p></div></div>
    <div class="section-title">Accounts</div>
    <div class="card account-card" id="kaggle-card">
      <div class="spread"><h3>Kaggle notebook runs</h3>${kg.connected ? `<span class="chip ok-chip">Connected as ${esc(kg.username)}</span>` : '<span class="chip">Not connected</span>'}</div>
      <p class="muted">Start and watch Kaggle notebook runs through Kaggle's official API. Orbit never signs in to websites in a browser.</p>
      <p class="muted tiny">kaggle.com → your avatar → Settings → API → Create New Token. Save the file, then pick it here.</p>
      <div class="btn-row">${kg.connected ? '<button class="btn danger" id="kaggle-disconnect">Disconnect</button>' : '<button class="btn primary" id="kaggle-choose">Choose kaggle.json</button>'}</div>
    </div>
    <div class="card account-card" id="runpod-card">
      <div class="spread"><h3>RunPod GPU machines</h3><span id="runpod-state">${rpState}</span></div>
      <p class="muted">Rent GPU machines on your own RunPod account. Where to find the key: runpod.io → Settings → API Keys → Create key.</p>
      <div class="runpod-key-row"><input id="runpod-key" type="password" autocomplete="new-password" placeholder="RunPod API key" aria-label="RunPod API key"><button class="btn primary" id="runpod-save">Save and test</button></div>
      <div class="btn-row">${rp.status !== 'none' ? '<button class="btn" id="runpod-replace">Replace key</button><button class="btn danger" id="runpod-disconnect">Disconnect</button>' : ''}</div>
      <div class="pubkey-box"><div class="spread"><span class="label">Orbit's SSH public key</span><button class="btn small" id="copy-pub-key">Copy</button></div><code id="pubkey">${esc(rp.public_key || '')}</code><div class="muted tiny">Orbit adds this key to every pod it creates.</div></div>
    </div>
    <div class="section-title">Storage</div>
    <div class="card"><div class="kv"><span>Library</span><code>${esc(s.library || '')}</code><span class="muted mono">${fmt(s.library_size)}</span></div>
      <div class="kv"><span>Snapshots</span><code>${esc(s.snapshots || '')}</code></div><div class="kv"><span>Exports</span><code>${esc(s.exports || '')}</code></div>
      <div class="kv"><span>Free disk</span><span></span><span class="muted mono">${fmt(s.free)}</span></div></div>
    <div class="section-title">Defaults</div>
    <div class="card"><div class="form-grid"><label>Default group<input id="settings-group" value="${esc(s.default_group || 'Default')}"></label><label>Snapshot name prefix<input id="settings-snapshot" value="${esc(s.snapshot_prefix || 'orbit-snapshot')}"></label></div><div class="btn-row"><button class="btn primary" id="save-defaults">Save defaults</button></div></div>
    <div class="section-title">About</div>
    <div class="card"><div class="spread"><div><h3>Orbit ${esc(s.version || '')}</h3><p class="muted">Runs locally at 127.0.0.1:8766. Linux machines are reached over SSH only. No tunnels.</p></div><button class="btn" id="reveal-data">Reveal app data folder</button></div></div>
  </div>`
  const rerender = async () => { state.status = await api('/api/status').catch(() => state.status); renderSettings(); renderRail() }
  const kchoose = $('#kaggle-choose')
  if (kchoose) kchoose.onclick = async () => {
    const path = await pickPath('kaggle')
    if (!path) return
    try { await api('/api/accounts/kaggle', { path }); toast('Kaggle connected'); await rerender() } catch (e) { toast(e.message, 'bad') }
  }
  const kdisc = $('#kaggle-disconnect')
  if (kdisc) kdisc.onclick = async () => {
    if (!await ask('Disconnect Kaggle', 'Remove the Kaggle credential from this laptop? Active runs on Kaggle are not stopped.', 'Disconnect')) return
    try { await api('/api/accounts/kaggle', undefined, 'DELETE'); toast('Kaggle disconnected'); await rerender() } catch (e) { toast(e.message, 'bad') }
  }
  $('#runpod-save').onclick = async () => {
    const keyEl = $('#runpod-key'), stateEl = $('#runpod-state'), btn = $('#runpod-save')
    const key = keyEl.value.trim()
    if (!key) { stateEl.innerHTML = '<span class="bad-text">Enter a RunPod API key.</span>'; keyEl.focus(); return }
    stateEl.textContent = 'Checking…'; btn.disabled = true
    try {
      const res = await api('/api/accounts/runpod', { api_key: key })
      keyEl.value = ''
      state.status = await api('/api/status')
      state.status.accounts.runpod = res
      toast(res.connected ? 'RunPod connected' : 'RunPod rejected the key', res.connected ? '' : 'bad')
    } catch (e) { toast(e.message, 'bad') }
    btn.disabled = false
    renderSettings(); renderRail()
  }
  const rreplace = $('#runpod-replace')
  if (rreplace) rreplace.onclick = () => $('#runpod-key').focus()
  const rdisc = $('#runpod-disconnect')
  if (rdisc) rdisc.onclick = async () => {
    if (!await ask('Disconnect RunPod', 'Remove the RunPod API key from this laptop? Pods on RunPod are not stopped and may still bill.', 'Disconnect')) return
    try { await api('/api/accounts/runpod', undefined, 'DELETE'); toast('RunPod disconnected'); await rerender() } catch (e) { toast(e.message, 'bad') }
  }
  $('#copy-pub-key').onclick = () => copyText(rp.public_key || '')
  $('#save-defaults').onclick = async () => {
    try {
      state.settings = await api('/api/settings', { default_group: $('#settings-group').value.trim() || 'Default', snapshot_prefix: $('#settings-snapshot').value.trim() || 'orbit-snapshot' }, 'PATCH')
      toast('Defaults saved'); renderSettings()
    } catch (e) { toast(e.message, 'bad') }
  }
  $('#reveal-data').onclick = async () => { try { await api('/api/settings/reveal', {}) } catch (e) { toast(e.message, 'bad') } }
}

// ------------------------------------------------------------------ navigation / refresh
async function refresh() {
  await refreshAllData()
  renderRail()
  if (current.view === 'machine') {
    const m = getCurrent()
    if (!m) { cleanupTab(); current = { view: 'home', id: null, tab: 'overview' }; renderHome(); return }
    renderHeader(m)
  }
}

async function onNavigate(detail) {
  detail = detail || {}
  if (detail.id) {
    if (!state.machines.find(x => x.id === detail.id)) await refreshAllData()
    openMachine(detail.id, detail.tab)
    return
  }
  const view = detail.view || 'home'
  if (view === 'home') {
    cleanupTab(); localStorage.removeItem('orbit.selected')
    current = { view: 'home', id: null, tab: 'overview' }
    await refreshAllData().catch(() => {})
    renderHome(); renderRail()
  } else if (view === 'notebooks') {
    cleanupTab(); current = { view: 'notebooks', id: null, tab: 'overview' }; localStorage.removeItem('orbit.selected'); renderRail()
    try { await notebooks() } catch (e) { main.innerHTML = `<div class="page"><div class="card"><p class="bad-text">${esc(e.message)}</p></div></div>` }
  } else if (view === 'data') {
    cleanupTab(); current = { view: 'data', id: null, tab: 'overview' }; localStorage.removeItem('orbit.selected'); renderRail()
    try { await dataPage() } catch (e) { main.innerHTML = `<div class="page"><div class="card"><p class="bad-text">${esc(e.message)}</p></div></div>` }
  } else if (view === 'secrets') {
    cleanupTab(); current = { view: 'secrets', id: null, tab: 'overview' }; localStorage.removeItem('orbit.selected'); renderRail()
    try { await secretsPage() } catch (e) { main.innerHTML = `<div class="page"><div class="card"><p class="bad-text">${esc(e.message)}</p></div></div>` }
  } else if (view === 'settings') {
    localStorage.removeItem('orbit.selected'); await showSettings()
  }
}

async function boot() {
  window.addEventListener('orbit:navigate', e => { onNavigate(e.detail).catch(err => toast(err.message, 'bad')) })
  window.addEventListener('orbit:refresh', () => { refresh().catch(() => {}) })
  window.addEventListener('orbit:new-machine', e => openNewMachine(e.detail?.provider || 'demo'))
  await refreshAllData()
  try { state.settings = await api('/api/settings') } catch (e) {}
  const saved = localStorage.getItem('orbit.selected')
  if (state.machines.length) {
    const pick = state.machines.find(m => m.id === saved) || state.machines[0]
    const tab = (localStorage.getItem(`orbit.tab.${pick.id}`) || 'overview')
    cleanupTab(); current = { view: 'machine', id: pick.id, tab: TABS.some(t => t[0] === tab) ? tab : 'overview' }
    localStorage.setItem('orbit.selected', pick.id)
    renderMachinePage(); renderRail()
  } else { current = { view: 'home', id: null, tab: 'overview' }; renderHome(); renderRail() }
  connectEvents()
  setupShortcuts()
  await pollSys()
  setInterval(pollSys, 4000)
  setInterval(() => { if (document.visibilityState === 'visible') refresh().catch(() => {}) }, 15000)
  document.addEventListener('click', () => {
    if ('Notification' in window && Notification.permission === 'default') { try { Notification.requestPermission().catch(() => {}) } catch (e) {} }
  }, { once: true })
}

boot().catch(e => { main.innerHTML = `<div class="page"><div class="card"><h2>Orbit could not load</h2><p class="bad-text">${esc(e.message)}</p></div></div>` })
