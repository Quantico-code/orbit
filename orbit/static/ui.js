// Shared UI helpers: API calls, dialogs, toasts, formatting, canvases.
export const main = document.getElementById('main')
export const rail = document.getElementById('rail')
const toastBox = document.getElementById('toasts')
let activeModal = null

export async function api(path, body, method) {
  const opts = { method: method || (body === undefined ? 'GET' : 'POST'), headers: {} }
  if (body instanceof FormData) opts.body = body
  else if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body) }
  let res
  try { res = await fetch(path, opts) } catch (e) { throw new Error('Orbit is not answering. Is the app still running?') }
  if (!res.ok) {
    const text = await res.text()
    let msg = text
    try { const data = JSON.parse(text); msg = data.detail || data.error || data.text || text } catch (e) {}
    if (typeof msg !== 'string') msg = JSON.stringify(msg)
    const err = new Error(msg || `Request failed (${res.status}).`)
    err.status = res.status
    throw err
  }
  if (res.status === 204) return null
  const type = res.headers.get('content-type') || ''
  return type.includes('application/json') ? res.json() : res.text()
}

export function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))
}

export function fmt(bytes) {
  if (bytes === null || bytes === undefined || isNaN(Number(bytes))) return '—'
  let n = Number(bytes)
  if (n < 1024) return `${n} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let i = -1
  do { n /= 1024; i++ } while (n >= 1024 && i < units.length - 1)
  return `${n >= 100 ? n.toFixed(0) : n >= 10 ? n.toFixed(1) : n.toFixed(2)} ${units[i]}`
}

export function date(ts) {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

export function dateOnly(ts) {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleDateString([], { year: 'numeric', month: 'short', day: 'numeric' })
}

export function duration(seconds) {
  seconds = Math.max(0, Math.floor(Number(seconds) || 0))
  const d = Math.floor(seconds / 86400), h = Math.floor((seconds % 86400) / 3600), m = Math.floor((seconds % 3600) / 60), s = seconds % 60
  if (d) return `${d}d ${h}h`
  if (h) return `${h}h ${String(m).padStart(2, '0')}m`
  if (m) return `${m}m ${String(s).padStart(2, '0')}s`
  return `${s}s`
}

export function shortTime(seconds) {
  seconds = Math.max(0, Math.floor(Number(seconds) || 0))
  const h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60)
  if (h) return `${h}h ${String(m).padStart(2, '0')}m`
  return `${m}m`
}

export function money(n) { return `$${Number(n || 0).toFixed(2)}` }

export function toast(text, kind = '') {
  if (!toastBox) return
  while (toastBox.children.length >= 3) toastBox.firstElementChild.remove()
  const el = document.createElement('div')
  el.className = `toast ${kind}`
  el.textContent = text
  toastBox.append(el)
  setTimeout(() => el.remove(), 4000)
}

export function closeModal() {
  if (!activeModal) return
  const m = activeModal
  activeModal = null
  m.overlay.remove()
  if (m.onCancel) { try { m.onCancel() } catch (e) {} }
}

export function modal(title, html, onSave, opts = {}) {
  if (activeModal) closeModal()
  const overlay = document.createElement('div')
  overlay.className = 'overlay'
  overlay.innerHTML = `<form class="modal ${opts.wide ? 'wide' : ''}">
    <div class="modal-head"><h3>${esc(title)}</h3><button type="button" class="icon" data-close aria-label="Close">✕</button></div>
    <div class="modal-body">${html}</div>
    <div class="form-error" role="alert"></div>
    <div class="modal-foot">${opts.hideSave ? `<button type="button" class="btn" data-close>${esc(opts.cancelText || 'Close')}</button>` : `<button type="button" class="btn" data-close>${esc(opts.cancelText || 'Cancel')}</button>
      <button type="submit" class="btn ${opts.danger ? 'danger-solid' : 'primary'}">${esc(opts.saveText || 'Save')}</button>`}</div>
  </form>`
  document.body.append(overlay)
  const form = overlay.querySelector('form')
  activeModal = { overlay, form, onCancel: opts.onCancel, resolve: opts.resolve }
  let saving = false
  overlay.addEventListener('mousedown', e => { if (e.target === overlay && !opts.sticky) closeModal() })
  overlay.querySelectorAll('[data-close]').forEach(b => b.addEventListener('click', closeModal))
  form.addEventListener('submit', async e => {
    e.preventDefault()
    if (saving) return
    const err = form.querySelector('.form-error')
    err.textContent = ''
    saving = true
    const submit = form.querySelector('[type=submit]')
    if (submit) submit.disabled = true
    try {
      const result = onSave ? await onSave(new FormData(form), form) : undefined
      if (result !== false) {
        if (activeModal && activeModal.form === form) { activeModal.onCancel = null; activeModal = null; overlay.remove() }
      }
    } catch (ex) {
      err.textContent = ex.message || 'Something went wrong.'
    }
    saving = false
    if (submit) submit.disabled = false
  })
  const first = form.querySelector('input:not([type=hidden]):not([type=checkbox]):not([type=radio]), textarea, select')
  if (first) setTimeout(() => first.focus(), 20)
  if (opts.onOpen) { try { opts.onOpen(form) } catch (e) { console.error(e) } }
  return form
}

export function ask(title, html, saveText = 'Confirm', opts = {}) {
  return new Promise(resolve => {
    let done = false
    const finish = value => { if (!done) { done = true; resolve(value) } }
    modal(title, `<div class="confirm-text">${html}</div>`, async () => { finish(true) }, {
      saveText, cancelText: opts.cancelText || 'Cancel', danger: opts.danger !== false,
      onCancel: () => finish(false), resolve: finish,
    })
  })
}

document.addEventListener('keydown', e => { if (e.key === 'Escape' && activeModal) { e.preventDefault(); closeModal() } })

export function navigate(detail) { window.dispatchEvent(new CustomEvent('orbit:navigate', { detail })) }
export function refreshState() { window.dispatchEvent(new Event('orbit:refresh')) }

export function notifyDesktop(title, body) {
  try {
    if (document.hidden && 'Notification' in window && Notification.permission === 'granted') new Notification(title, { body })
  } catch (e) {}
}

export async function copyText(text) {
  try { await navigator.clipboard.writeText(text) } catch (e) {
    const ta = document.createElement('textarea')
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0'
    document.body.append(ta); ta.select()
    try { document.execCommand('copy') } catch (err) {}
    ta.remove()
  }
  toast('Copied to clipboard')
}

// Hand-written canvas sparkline, no chart library.
export function spark(canvas, values, color = '#58A6FF') {
  if (!canvas) return
  const dpr = window.devicePixelRatio || 1
  const w = Math.max(40, canvas.clientWidth || 120), h = Math.max(18, canvas.clientHeight || 28)
  canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr)
  const ctx = canvas.getContext('2d')
  ctx.scale(dpr, dpr)
  ctx.clearRect(0, 0, w, h)
  const vals = (values || []).filter(v => typeof v === 'number' && isFinite(v))
  if (!vals.length) return
  const lo = Math.min(...vals), hi = Math.max(...vals)
  const span = Math.max(1e-6, hi - lo)
  const pad = 3
  const pts = vals.map((v, i) => [pad + (w - pad * 2) * (vals.length === 1 ? 0.5 : i / (vals.length - 1)), h - pad - ((v - lo) / span) * (h - pad * 2)])
  ctx.beginPath()
  pts.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y))
  ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.lineJoin = 'round'; ctx.lineCap = 'round'
  ctx.stroke()
  const last = pts[pts.length - 1]
  ctx.beginPath(); ctx.arc(last[0], last[1], 2, 0, Math.PI * 2); ctx.fillStyle = color; ctx.fill()
}

export function gpuLabel(machine) {
  if (!machine) return ''
  if (machine.provider === 'demo') return 'No GPU (demo)'
  const name = machine.gpu_name || machine.accelerator
  if (!name || name === 'GPU') return machine.provider === 'runpod' ? 'GPU' : 'No GPU'
  const short = String(name).replace(/^NVIDIA\s+/i, '').replace(/^GeForce\s+/i, '').replace(/^Tesla\s+/i, '')
  return machine.gpu_total_mb ? `${short} · ${Math.round(machine.gpu_total_mb / 1024)} GB` : short
}

export function statusClass(status) {
  if (['ready', 'complete'].includes(status)) return 'ok'
  if (['booting', 'starting', 'queued', 'running', 'busy'].includes(status)) return 'warn'
  if (['error', 'lost'].includes(status)) return 'bad'
  return 'mute'
}

export function statusLabel(status) {
  return ({ ready: 'Ready', booting: 'Booting', starting: 'Starting', stopped: 'Stopped', lost: 'Lost', error: 'Error', busy: 'Busy' })[status] || status || 'Stopped'
}

export function sleep(ms) { return new Promise(r => setTimeout(r, ms)) }

// Poll an agent job every 500 ms and stream new output lines.
export function followJob(machineId, jobId, onUpdate) {
  let stopped = false, seen = 0, timer = null
  const done = new Promise(resolve => {
    async function tick() {
      if (stopped) return resolve(null)
      try {
        const job = await api(`/api/machines/${machineId}/jobs/${jobId}`)
        const lines = job.output || []
        const fresh = lines.slice(seen)
        seen = lines.length
        onUpdate({ ...job, fresh, seen })
        if (!job.running) { stopped = true; resolve(job); return }
      } catch (e) {
        onUpdate({ running: false, exit_code: -1, fresh: [e.message], error: e.message })
        stopped = true; return resolve(null)
      }
      timer = setTimeout(tick, 500)
    }
    tick()
  })
  return { promise: done, stop() { stopped = true; clearTimeout(timer) } }
}
