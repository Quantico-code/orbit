// Notebooks view: Kaggle runs (official Kaggle API only) and saved Colab links.
import { api, esc, fmt, date, modal, ask, toast, main, navigate, refreshState, statusClass, statusLabel, copyText } from './ui.js'

const ACCOUNT = '/api/accounts/kaggle'
const RUNS = '/api/notebooks/runs'
const COLAB = '/api/notebooks/colab'
const RUN_TABS = [['kaggle', 'Kaggle runs'], ['colab', 'Colab links']]
const ACCELERATORS = [
  ['None', 'CPU only. No GPU is assigned.'],
  ['CPU', 'CPU only. No GPU is assigned.'],
  ['T4 ×2', 'Two T4 GPUs. Kaggle GPU quota applies.'],
  ['P100', 'One P100 GPU. Kaggle GPU quota applies.'],
  ['L4 ×4', 'Four L4 GPUs. Kaggle GPU quota applies.'],
]

let activeTab = 'kaggle'
let pollTimer = null
let account = null
let runs = []
let scriptsCache = []
let outputsCache = {}
let selectedRunId = null
let colabLinks = []

function runStatusLabel(status) { return ({ queued: 'Running', running: 'Running', complete: 'Complete', error: 'Error' })[status] || statusLabel(status) }
function runStatusClass(status) { return ({ queued: 'warn', running: 'warn', complete: 'ok', error: 'bad' })[status] || statusClass(status) }
function runUrl(run) { return `https://www.kaggle.com/code/${run.kernel_ref}` }
function selectedRun() { return runs.find(r => r.id === selectedRunId) || null }
function encOutName(name) { return String(name).split('/').map(encodeURIComponent).join('/') }
function snapshot() { return JSON.stringify({ account, runs, sel: selectedRunId, outs: selectedRunId ? (outputsCache[selectedRunId] || null) : null }) }

async function openExternal(url) {
  try { await api('/api/open-external', { url }); return true } catch (e) { toast(e.message, 'bad'); return false }
}

export async function notebooks(tab) {
  if (tab === 'kaggle' || tab === 'colab') activeTab = tab
  else { const saved = localStorage.getItem('orbit.notebooks.tab'); if (saved === 'colab' || saved === 'kaggle') { if (!main.querySelector('#notebooks-page')) activeTab = saved } }
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
  main.innerHTML = `<div class="page" id="notebooks-page">
    <div class="page-head"><div><h1>Notebooks</h1><p class="muted">Start Kaggle notebook runs with your own Kaggle account, or keep links to Colab notebooks.</p></div></div>
    <div class="tabs-row" role="tablist">${RUN_TABS.map(([id, label]) => `<button class="tab ${activeTab === id ? 'active' : ''}" role="tab" data-ntab="${id}">${label}</button>`).join('')}</div>
    <div id="nb-content"><div class="card"><p class="muted">Loading…</p></div></div>
  </div>`
  main.querySelectorAll('[data-ntab]').forEach(b => b.onclick = () => {
    if (activeTab === b.dataset.ntab) return
    activeTab = b.dataset.ntab; localStorage.setItem('orbit.notebooks.tab', activeTab)
    main.querySelectorAll('[data-ntab]').forEach(x => x.classList.toggle('active', x.dataset.ntab === activeTab))
    loadContent()
  })
  await loadContent()
  pollTimer = setInterval(pollTick, 4000)
}

async function loadContent() {
  const box = main.querySelector('#nb-content'); if (!box) return
  box.innerHTML = '<div class="card"><p class="muted">Loading…</p></div>'
  try {
    if (activeTab === 'kaggle') {
      await fetchKaggle()
      if (!main.querySelector('#nb-content')) return
      renderKaggle()
    } else {
      colabLinks = await api(COLAB)
      if (!main.querySelector('#nb-content')) return
      renderColab()
    }
  } catch (e) {
    if (box.isConnected) box.innerHTML = `<div class="card"><p class="bad-text">${esc(e.message)}</p><button class="btn" id="nb-retry">Retry</button></div>`
    const retry = box.querySelector('#nb-retry'); if (retry) retry.onclick = loadContent
  }
}

async function fetchKaggle() {
  const [acc, list, scripts] = await Promise.all([api(ACCOUNT), api(RUNS), api('/api/scripts').catch(() => scriptsCache)])
  account = acc; runs = list || []; scriptsCache = scripts || []
  if (!selectedRunId || !runs.some(r => r.id === selectedRunId)) selectedRunId = runs[0]?.id || null
  const sel = selectedRun()
  if (sel && sel.status === 'complete' && outputsCache[sel.id] === undefined) {
    try { await fetchOutputs(sel.id) } catch (e) { /* the detail panel shows the error if retried */ }
  }
}

async function fetchOutputs(rid) {
  const list = await api(`${RUNS}/${rid}/outputs`)
  outputsCache[rid] = list || []
  return outputsCache[rid]
}

async function pollTick() {
  if (!document.getElementById('notebooks-page')) { if (pollTimer) { clearInterval(pollTimer); pollTimer = null } return }
  if (document.hidden || activeTab !== 'kaggle') return
  const before = snapshot()
  try {
    await fetchKaggle()
    if (snapshot() !== before && document.getElementById('nb-content') && activeTab === 'kaggle') renderKaggle()
  } catch (e) { /* keep the last shown state; the next tick retries */ }
}

// ------------------------------------------------------------------ Kaggle
function renderKaggle() {
  const box = main.querySelector('#nb-content'); if (!box) return
  if (!account?.connected) {
    box.innerHTML = `<div class="card connect-prompt">
      <div class="big-letter">K</div>
      <h3>Connect Kaggle to start notebook runs</h3>
      <p class="muted">Orbit starts and watches Kaggle notebook runs through Kaggle's official API, using your own account. No browser automation and no password sharing.</p>
      <p class="muted tiny">kaggle.com → your avatar → Settings → API → Create New Token. Save kaggle.json, then connect it in Settings.</p>
      <button class="btn primary" id="kg-connect-settings">Connect Kaggle in Settings</button>
    </div>`
    box.querySelector('#kg-connect-settings').onclick = () => navigate({ view: 'settings' })
    return
  }
  if (!runs.length) {
    box.innerHTML = `<div class="card"><div class="spread"><div><h3>Kaggle runs</h3><p class="muted">Connected as <b>${esc(account.username)}</b>. Push a saved Python script as a private Kaggle notebook and watch it run.</p></div><button class="btn primary" id="run-new">＋ New Kaggle run</button></div>
      <div class="empty-state"><div class="empty-icon">▤</div><h3>No Kaggle runs yet</h3><p class="muted">Choose a script from your Scripts library, a title and an accelerator. Orbit pushes the notebook, watches its status and downloads the outputs when it completes.</p><button class="btn primary" id="run-new-empty">＋ New Kaggle run</button></div></div>`
    box.querySelector('#run-new').onclick = newKaggleRun
    box.querySelector('#run-new-empty').onclick = newKaggleRun
    return
  }
  if (!selectedRun() && runs[0]) selectedRunId = runs[0].id
  box.innerHTML = `<div class="spread runs-head"><div class="muted tiny">Signed in with Kaggle as <b class="ok-text">${esc(account.username)}</b> · status refreshes every few seconds (Kaggle itself is checked every 15 seconds).</div><button class="btn primary" id="run-new">＋ New Kaggle run</button></div>
    <div class="runs-layout">
      <div class="card runs-list"><div class="table-scroll"><table class="runs-table"><thead><tr><th>Title</th><th>Status</th><th>Accelerator</th><th>Started</th></tr></thead><tbody>
        ${runs.map(r => `<tr data-run="${esc(r.id)}" class="${r.id === selectedRunId ? 'selected' : ''}"><td><b>${esc(r.title)}</b><div class="mono tiny muted">${esc(r.kernel_ref)}</div></td><td><span class="status-chip ${runStatusClass(r.status)}"><i class="dot"></i>${esc(runStatusLabel(r.status))}</span></td><td class="tiny">${esc(r.accelerator || 'None')}</td><td class="tiny muted">${esc(date(r.started_at))}</td></tr>`).join('')}
      </tbody></table></div></div>
      <div class="card run-detail" id="run-detail">${detailHtml(selectedRun())}</div>
    </div>`
  box.querySelector('#run-new').onclick = newKaggleRun
  box.querySelectorAll('[data-run]').forEach(tr => tr.onclick = async () => {
    selectedRunId = tr.dataset.run
    const sel = selectedRun()
    if (sel && sel.status === 'complete' && outputsCache[sel.id] === undefined) { try { await fetchOutputs(sel.id) } catch (e) {} }
    renderKaggle()
  })
  wireDetail(box.querySelector('#run-detail'), selectedRun())
}

function stepsFor(run) {
  const status = run.status || 'queued'
  let current = 0
  let failed = false
  if (status === 'complete') current = 4
  else if (status === 'error') { failed = true; current = 3 }
  else if (status === 'running') current = 3
  else if (status === 'queued') current = /push/i.test(run.message || '') ? 2 : 1
  return [
    { label: 'Queued', state: current > 1 ? 'done' : 'active' },
    { label: 'Pushing notebook', state: current > 2 ? 'done' : current === 2 ? 'active' : 'todo' },
    { label: 'Running on Kaggle', state: current > 3 ? 'done' : current === 3 ? (failed ? 'bad' : 'active') : 'todo' },
    { label: 'Outputs', state: current >= 4 ? 'done' : 'todo' },
  ]
}

function detailHtml(run) {
  if (!run) return '<p class="muted">Select a run to see its details.</p>'
  const script = scriptsCache.find(s => s.id === run.script_id)
  const steps = stepsFor(run)
  const outs = outputsCache[run.id]
  const canRetry = ['complete', 'error'].includes(run.status)
  const outputsBlock = run.status === 'complete'
    ? (outs === undefined ? '<p class="muted tiny">Loading outputs…</p>'
      : outs.length ? `<div class="output-list">${outs.map(o => `<div class="output-row"><div class="output-name"><span>▤</span><span class="mono tiny">${esc(o.name)}</span><span class="muted tiny">${fmt(o.size)}</span></div><div class="btn-row"><a class="btn small" href="${RUNS}/${encodeURIComponent(run.id)}/outputs/${encOutName(o.name)}/download">Download</a><button class="btn small" data-save-output="${esc(o.name)}">Save to library</button></div></div>`).join('')}</div>`
      : '<p class="muted tiny">Kaggle reported no output files for this run.</p>')
    : (run.status === 'error' ? '<p class="muted tiny">Outputs are available only if Kaggle completed the run. Use Open on Kaggle to read the log.</p>' : '<p class="muted tiny">Outputs appear here after the run completes on Kaggle.</p>')
  return `<div class="spread"><h3>${esc(run.title)}</h3><button class="icon" id="run-close" title="Clear selection" aria-label="Clear selection">✕</button></div>
    <div class="muted tiny mono">${esc(run.kernel_ref)}</div>
    <div class="run-status-line"><span class="status-chip ${runStatusClass(run.status)}"><i class="dot"></i>${esc(runStatusLabel(run.status))}</span><span class="chip">${esc(run.accelerator || 'None')}</span><span class="muted tiny">${esc(date(run.started_at))}</span></div>
    <div class="notice">${esc(run.message || 'Waiting for Kaggle…')}</div>
    <ol class="timeline">${steps.map(s => `<li class="tl-${s.state}"><span class="tl-dot"></span><span>${esc(s.label)}</span></li>`).join('')}</ol>
    <div class="btn-row"><button class="btn primary" id="run-open-kaggle">Open on Kaggle</button><button class="btn danger" id="run-stop-kaggle">Stop on Kaggle</button></div>
    <div class="run-section"><div class="spread"><h4>Script</h4><span class="muted tiny">${script ? esc(script.name) : ''}</span></div>${script ? `<pre class="run-script-preview">${esc(script.code || '')}</pre>` : '<p class="muted tiny">This script is no longer in the Scripts library. The notebook on Kaggle still has the code.</p>'}</div>
    <div class="run-section"><div class="spread"><h4>Outputs</h4>${canRetry ? '<button class="btn small" id="run-retry-outputs">Retry download</button>' : ''}</div>${outputsBlock}</div>`
}

function wireDetail(root, run) {
  if (!root || !run) return
  const open = root.querySelector('#run-open-kaggle'), stop = root.querySelector('#run-stop-kaggle'), close = root.querySelector('#run-close')
  if (open) open.onclick = () => openExternal(runUrl(run))
  if (stop) stop.onclick = async () => { if (await openExternal(runUrl(run))) toast('Use Stop session on Kaggle to stop this run.') }
  if (close) close.onclick = () => { selectedRunId = null; renderKaggle() }
  const retry = root.querySelector('#run-retry-outputs')
  if (retry) retry.onclick = async () => {
    retry.disabled = true; retry.textContent = 'Downloading…'
    try {
      await api(`${RUNS}/${run.id}/outputs`, {})
      delete outputsCache[run.id]
      await fetchKaggle()
      toast('Outputs refreshed from Kaggle'); renderKaggle()
    } catch (e) { toast(e.message, 'bad'); retry.disabled = false; retry.textContent = 'Retry download' }
  }
  root.querySelectorAll('[data-save-output]').forEach(b => b.onclick = async () => {
    const name = b.dataset.saveOutput
    b.disabled = true
    try {
      await api(`${RUNS}/${run.id}/outputs/${encOutName(name)}/save`, {})
      toast('Saved to the Data page'); refreshState()
    } catch (e) { toast(e.message, 'bad') }
    b.disabled = false
  })
}

export async function newKaggleRun() {
  let acc
  try { acc = await api(ACCOUNT) } catch (e) { toast(e.message, 'bad'); return }
  if (!acc.connected) {
    const go = await ask('Connect Kaggle', 'Connect Kaggle in Settings before starting a notebook run. Orbit uses Kaggle\'s official API with your own account.', 'Open Settings', { danger: false, cancelText: 'Close' })
    if (go) navigate({ view: 'settings' })
    return
  }
  let scripts = []
  try { scripts = await api('/api/scripts') } catch (e) { toast(e.message, 'bad'); return }
  if (!scripts.length) {
    modal('No scripts yet', '<p class="muted">Create a Python script on a machine\'s Scripts tab first. Then start a Kaggle run with it.</p>', null, { hideSave: true, cancelText: 'Close' })
    return
  }
  const notes = Object.fromEntries(ACCELERATORS)
  const html = `<label>Title<input name="title" required placeholder="Train a small model" maxlength="100"></label>
    <label>Script<select name="script_id" id="kg-script" required>${scripts.map(s => `<option value="${esc(s.id)}">${esc(s.name)}</option>`).join('')}</select></label>
    <div><div class="spread"><span class="label">Script preview</span><span class="muted tiny">Pushed as a private Kaggle notebook</span></div><pre class="run-script-preview" id="kg-script-preview"></pre></div>
    <label>Accelerator<select name="accelerator" id="kg-accel">${ACCELERATORS.map(([label]) => `<option value="${esc(label)}" data-note="${esc(notes[label])}">${esc(label)}</option>`).join('')}</select></label>
    <p class="muted tiny" id="kg-accel-note">${esc(notes['None'])}</p>
    <p class="muted tiny">Kaggle runs use your Kaggle account's GPU quota. Orbit writes the script into a notebook, pushes it with the official CLI, checks its status every 15 seconds and downloads outputs on completion. To stop a run, Open or Stop on Kaggle and use Stop session there.</p>`
  modal('New Kaggle run', html, async fd => {
    const title = String(fd.get('title') || '').trim()
    const scriptId = String(fd.get('script_id') || '')
    const accelerator = String(fd.get('accelerator') || 'None')
    if (!title) throw new Error('Enter a title.')
    if (!scriptId) throw new Error('Choose a script.')
    const run = await api(RUNS, { title, script_id: scriptId, accelerator })
    activeTab = 'kaggle'; localStorage.setItem('orbit.notebooks.tab', 'kaggle')
    selectedRunId = run.id; delete outputsCache[run.id]
    toast('Run queued on Kaggle'); refreshState()
    if (document.getElementById('notebooks-page')) await notebooks('kaggle')
    else navigate({ view: 'notebooks' })
  }, {
    saveText: 'Start run', wide: true,
    onOpen: f => {
      const sel = f.querySelector('#kg-script'), preview = f.querySelector('#kg-script-preview'), accel = f.querySelector('#kg-accel'), note = f.querySelector('#kg-accel-note')
      const syncScript = () => { const s = scripts.find(x => x.id === sel.value); preview.textContent = s?.code || '' }
      sel.onchange = syncScript; syncScript()
      accel.onchange = () => { note.textContent = accel.selectedOptions[0]?.dataset.note || '' }
    },
  })
}

// ------------------------------------------------------------------ Colab links
function renderColab() {
  const box = main.querySelector('#nb-content'); if (!box) return
  box.innerHTML = `<div class="spread runs-head"><div><h3>Colab links</h3><p class="muted tiny">Saved links open in your default browser. Orbit never signs in to Google, starts, stops or watches Colab notebooks.</p></div><button class="btn primary" id="colab-add">＋ Add link</button></div>
    <div class="card">${colabLinks.length ? `<div class="colab-list">${colabLinks.map(l => `<div class="colab-row" data-id="${esc(l.id)}"><div class="colab-main"><b>${esc(l.title)}</b><div class="mono tiny muted ellipsis" title="${esc(l.url)}">${esc(l.url)}</div><div class="muted tiny">Added ${esc(date(l.created_at))}</div></div>
      <div class="btn-row"><button class="btn small primary" data-colab-open="${esc(l.id)}">Open</button><button class="btn small" data-colab-copy="${esc(l.id)}">Copy</button><button class="btn small danger" data-colab-delete="${esc(l.id)}">Delete</button></div></div>`).join('')}</div>`
      : `<div class="empty-state"><div class="empty-icon">▤</div><h3>No Colab links yet</h3><p class="muted">Add a link to a notebook on Google Drive. Open it in Colab from here whenever you need it.</p><button class="btn primary" id="colab-add-empty">＋ Add link</button></div>`}</div>
    <p class="muted tiny">Only links that start with https://colab.research.google.com/ can be saved. Orbit does not run or control these notebooks.</p>`
  box.querySelector('#colab-add').onclick = addColabLink
  const empty = box.querySelector('#colab-add-empty'); if (empty) empty.onclick = addColabLink
  box.querySelectorAll('[data-colab-open]').forEach(b => b.onclick = async () => {
    try { await api(`${COLAB}/${b.dataset.colabOpen}/open`, {}); } catch (e) { toast(e.message, 'bad') }
  })
  box.querySelectorAll('[data-colab-copy]').forEach(b => b.onclick = () => { const l = colabLinks.find(x => x.id === b.dataset.colabCopy); if (l) copyText(l.url) })
  box.querySelectorAll('[data-colab-delete]').forEach(b => b.onclick = async () => {
    const l = colabLinks.find(x => x.id === b.dataset.colabDelete); if (!l) return
    if (!await ask('Delete Colab link', `Remove “${esc(l.title)}” from Orbit? The notebook on Google Drive is not touched.`, 'Delete')) return
    try { await api(`${COLAB}/${l.id}`, undefined, 'DELETE'); toast('Colab link deleted'); await loadContent() } catch (e) { toast(e.message, 'bad') }
  })
}

function addColabLink() {
  modal('Add Colab link', `<label>Title<input name="title" required placeholder="Fine-tune notebook"></label><label>Link<input name="url" required type="url" placeholder="https://colab.research.google.com/drive/…" spellcheck="false"></label><p class="muted tiny">Paste a link that starts with https://colab.research.google.com/</p>`, async fd => {
    const title = String(fd.get('title') || '').trim()
    const url = String(fd.get('url') || '').trim()
    if (!title) throw new Error('Enter a title.')
    if (!url.startsWith('https://colab.research.google.com/')) throw new Error('Enter a Colab link that starts with https://colab.research.google.com/')
    await api(COLAB, { title, url })
    activeTab = 'colab'; localStorage.setItem('orbit.notebooks.tab', 'colab')
    toast('Colab link saved')
    await loadContent()
  }, { saveText: 'Save link' })
}
