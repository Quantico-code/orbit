// Secrets and Data pages, plus their dialogs (also used from the command palette).
import { api, esc, modal, ask, toast, main, fmt, date, refreshState } from './ui.js'

const S = '/api/secrets', D = '/api/data'
let viewSeq = 0
let docMenuCloser = null

const machinesList = () => api('/api/machines')
const groupsOf = ms => [...new Set(ms.map(m => m.grp || 'Default'))]

function closeMenus() { document.querySelectorAll('.menu-pop.open').forEach(el => el.classList.remove('open')) }
function bindMenuCloser() {
  if (docMenuCloser) document.removeEventListener('click', docMenuCloser)
  docMenuCloser = e => { if (!e.target.closest('.menu-wrap')) closeMenus() }
  document.addEventListener('click', docMenuCloser)
}

function menuHtml(actions) {
  return `<div class="menu-wrap"><button class="icon menu-btn" type="button" data-menu-button aria-label="Actions" title="Actions">⋯</button><div class="menu-pop">${actions.map(a => `<button type="button" data-menu-act="${a.act}">${esc(a.label)}</button>`).join('')}</div></div>`
}
function wireMenus(root, handlers) {
  root.querySelectorAll('[data-menu-button]').forEach(btn => btn.onclick = e => {
    e.stopPropagation()
    const pop = btn.closest('.menu-wrap').querySelector('.menu-pop')
    const open = pop.classList.contains('open'); closeMenus(); if (!open) pop.classList.add('open')
  })
  root.querySelectorAll('.menu-pop [data-menu-act]').forEach(btn => btn.onclick = e => {
    e.stopPropagation(); const row = btn.closest('tr')
    const id = row?.dataset.id
    closeMenus()
    const fn = handlers[btn.dataset.menuAct]
    if (fn) fn(id)
  })
}

function scopeNames(scope, ms) {
  if (!scope) return []
  if (scope.all) return ['All machines']
  const names = []
  for (const id of scope.machine_ids || []) { const m = ms.find(x => x.id === id); names.push(m ? m.name : 'Removed machine') }
  for (const g of scope.groups || []) names.push(`Group: ${g}`)
  return names
}

function scopeFields(ms, scope = {}) {
  const kind = scope.all ? 'all' : (scope.machine_ids?.length ? 'machine_ids' : (scope.groups?.length ? 'groups' : 'all'))
  const groups = groupsOf(ms)
  return `<div class="form-section"><h4>Attach to</h4><div class="scope-radios">
      <label class="inline"><input type="radio" name="scope" value="all" ${kind === 'all' ? 'checked' : ''}> All machines</label>
      <label class="inline"><input type="radio" name="scope" value="machine_ids" ${kind === 'machine_ids' ? 'checked' : ''}> Only these machines</label>
      <label class="inline"><input type="radio" name="scope" value="groups" ${kind === 'groups' ? 'checked' : ''}> Groups</label>
    </div>
    <div data-scope-panel="machine_ids" class="${kind === 'machine_ids' ? '' : 'hidden'}"><div class="check-list">${ms.length ? ms.map(m => `<label class="check-row"><input type="checkbox" name="mid" value="${esc(m.id)}" ${(scope.machine_ids || []).includes(m.id) ? 'checked' : ''}> <span>${esc(m.name)}</span><span class="muted tiny">${esc(m.grp || 'Default')}</span></label>`).join('') : '<span class="muted">No machines yet.</span>'}</div></div>
    <div data-scope-panel="groups" class="${kind === 'groups' ? '' : 'hidden'}"><div class="check-list">${groups.length ? groups.map(g => `<label class="check-row"><input type="checkbox" name="grp" value="${esc(g)}" ${(scope.groups || []).includes(g) ? 'checked' : ''}> <span>${esc(g)}</span></label>`).join('') : '<span class="muted tiny">No groups yet. Groups come from machines.</span>'}</div></div>
    <p class="muted tiny">Existing machines get these values as environment variables when they start or when you push secrets.</p></div>`
}
function wireScope(form) {
  const radios = [...form.querySelectorAll('[name=scope]')]
  const sync = () => {
    const kind = radios.find(r => r.checked)?.value || 'all'
    form.querySelectorAll('[data-scope-panel]').forEach(p => p.classList.toggle('hidden', p.dataset.scopePanel !== kind))
  }
  radios.forEach(r => r.onchange = sync)
  sync()
}
function readScope(fd) {
  const kind = fd.get('scope') || 'all'
  if (kind === 'all') return { all: true }
  if (kind === 'machine_ids') {
    const ids = fd.getAll('mid'); if (!ids.length) throw new Error('Choose at least one machine.')
    return { machine_ids: ids }
  }
  const groups = fd.getAll('grp'); if (!groups.length) throw new Error('Choose at least one group.')
  return { groups }
}

// ------------------------------------------------------------------ Secrets
export async function secrets() { await renderSecrets() }

async function renderSecrets() {
  const seq = ++viewSeq
  const [rows, ms] = await Promise.all([api(S), machinesList()])
  if (seq !== viewSeq) return
  main.innerHTML = `<div class="page" id="secrets-page">
    <div class="page-head"><div><h1>Secrets</h1><p class="muted">API keys and tokens for your machines. Values are encrypted on this laptop, shown masked, and sent as environment variables when a machine starts.</p></div><button class="btn primary" id="secret-add">＋ Add secret</button></div>
    <div class="notice">Changed a secret? <b>Restart or send to running machines</b> so they get the new value.</div>
    <div class="card table-card">${rows.length ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>Key</th><th>Value</th><th>Attached to</th><th>Updated</th><th></th></tr></thead><tbody>
      ${rows.map(s => `<tr data-id="${esc(s.id)}"><td><code class="secret-key">${esc(s.key)}</code></td><td class="mono muted">${esc(s.masked)}</td>
        <td><div class="chip-row tight">${scopeNames(s.scope, ms).map(n => `<span class="chip">${esc(n)}</span>`).join('') || '<span class="muted tiny">Not attached</span>'}</div></td>
        <td class="muted tiny">${esc(date(s.updated_at))}</td><td class="menu-cell">${menuHtml([{ act: 'edit', label: 'Edit value' }, { act: 'scope', label: 'Change machines' }, { act: 'delete', label: 'Delete' }])}</td></tr>`).join('')}
      </tbody></table></div>` : `<div class="empty-state"><div class="empty-icon">✱</div><h3>No secrets yet</h3><p class="muted">Add a key like HF_TOKEN once. Then attach it to machines. The value stays encrypted on this laptop.</p><button class="btn primary" id="secret-add-empty">＋ Add secret</button></div>`}</div>
    <p class="muted tiny">Need to change machines for an existing secret? Use the ⋯ menu. New secrets are not sent until a machine restarts or you press Push secrets.</p>
  </div>`
  bindMenuCloser()
  const openAdd = () => addSecret()
  const addBtn = main.querySelector('#secret-add'); if (addBtn) addBtn.onclick = openAdd
  const addEmpty = main.querySelector('#secret-add-empty'); if (addEmpty) addEmpty.onclick = openAdd
  wireMenus(main.querySelector('#secrets-page'), {
    edit: id => { const s = rows.find(x => x.id === id); if (s) addSecret(s) },
    scope: id => { const s = rows.find(x => x.id === id); if (s) addSecret(s, true) },
    delete: id => { const s = rows.find(x => x.id === id); if (s) deleteSecret(s) },
  })
}

async function deleteSecret(s) {
  if (!await ask('Delete secret', `Delete the secret <code>${esc(s.key)}</code>? Machines that are already running keep their copy until they stop or restart.`, 'Delete')) return
  try {
    await api(`${S}/${s.id}`, undefined, 'DELETE')
    toast(`Secret ${s.key} deleted`); refreshState()
    if (document.getElementById('secrets-page')) await renderSecrets()
  } catch (e) { toast(e.message, 'bad') }
}

export async function addSecret(secret = null, scopeOnly = false) {
  let ms = []
  try { ms = await machinesList() } catch (e) { toast(e.message, 'bad'); return }
  const editing = !!secret
  const scope = secret?.scope || { all: true }
  const title = !editing ? 'Add secret' : scopeOnly ? `Change machines · ${secret.key}` : `Edit value · ${secret.key}`
  const html = `
    ${!editing ? `<label>Key<input name="key" class="mono" required autocomplete="off" spellcheck="false" placeholder="HF_TOKEN" style="text-transform:uppercase"></label>
      <p class="muted tiny">2–64 letters, digits or underscores. Start with a letter. Keys are stored in upper case.</p>` : ''}
    ${!scopeOnly ? `<label>Value<input name="value" type="password" autocomplete="new-password" ${editing ? '' : 'required'} placeholder="${editing ? 'Leave empty to keep the current value' : 'Paste the value'}"></label>
      <label class="inline check-row"><input type="checkbox" data-show-value> Show value</label>` : ''}
    ${(!editing || scopeOnly) ? scopeFields(ms, scope) : ''}`
  const form = modal(title, html, async (fd) => {
    if (!editing) {
      const key = String(fd.get('key') || '').trim().toUpperCase()
      const value = String(fd.get('value') || '')
      if (!key) throw new Error('Enter a key name.')
      if (!value) throw new Error('Enter a value.')
      const targetScope = readScope(fd)
      const existing = await api(S)
      if ((existing || []).some(x => x.key === key)) throw new Error(`${key} already exists. Edit its value or machines in the table.`)
      await api(S, { key, value, scope: targetScope })
      toast(`Secret ${key} saved`)
    } else if (scopeOnly) {
      const targetScope = readScope(fd)
      await api(`${S}/${secret.id}`, { scope: targetScope }, 'PATCH')
      toast(`Machines updated for ${secret.key}`)
    } else {
      const value = String(fd.get('value') || '')
      if (!value) throw new Error('Enter a new value.')
      await api(`${S}/${secret.id}`, { value }, 'PATCH')
      toast(`Secret ${secret.key} updated`)
    }
    refreshState()
    if (document.getElementById('secrets-page')) await renderSecrets()
  }, {
    saveText: !editing ? 'Save secret' : scopeOnly ? 'Save machines' : 'Save value',
    onOpen: f => {
      if (!editing || scopeOnly) wireScope(f)
      const show = f.querySelector('[data-show-value]'), value = f.querySelector('[name=value]')
      if (show && value) show.onchange = () => { value.type = show.checked ? 'text' : 'password' }
    },
  })
  return form
}

// ------------------------------------------------------------------ Data
export async function data() { await renderData() }

async function renderData() {
  const seq = ++viewSeq
  const [res, ms] = await Promise.all([api(D), machinesList()])
  if (seq !== viewSeq) return
  const items = res.items || []
  main.innerHTML = `<div class="page" id="data-page">
    <div class="page-head"><div><h1>Data</h1><p class="muted">Files and folders on this laptop that machines can use. Attach an item to a machine and it is copied into the work folder as Inputs.</p></div><button class="btn primary" id="data-add">＋ Add data</button></div>
    <p class="muted tiny ssh-note">On SSH machines, changed files are copied when you restart the machine. Inputs are read-only inside the machine.</p>
    <div class="card table-card">${items.length ? `<div class="table-scroll"><table class="data-table"><thead><tr><th>Name</th><th>Size</th><th>Attached to</th><th>Added</th><th></th></tr></thead><tbody>
      ${items.map(it => `<tr data-id="${esc(it.id)}"><td><div class="data-name"><span class="file-ico">${it.kind === 'folder' ? '▣' : '▤'}</span><div><b>${esc(it.name)}</b>${it.description ? `<div class="muted tiny">${esc(it.description)}</div>` : ''}<div class="muted tiny mono">${esc(it.kind || 'file')}</div></div></div></td>
        <td class="mono tiny">${fmt(it.size_bytes)}</td>
        <td><div class="chip-row tight">${(it.machine_ids || []).length ? it.machine_ids.map(id => { const m = ms.find(x => x.id === id); return `<span class="chip attach-chip">${esc(m ? m.name : 'Removed machine')}<button class="chip-x" type="button" data-detach="${esc(id)}" data-item="${esc(it.id)}" title="Detach from ${esc(m ? m.name : 'machine')}" aria-label="Detach">×</button></span>` }).join('') : '<span class="muted tiny">Not attached</span>'}</div></td>
        <td class="muted tiny">${esc(date(it.created_at))}</td><td class="menu-cell">${menuHtml([{ act: 'attach', label: 'Attach to machines…' }, { act: 'rename', label: 'Rename' }, { act: 'delete', label: 'Delete' }])}</td></tr>`).join('')}
      </tbody></table></div>` : `<div class="empty-state"><div class="empty-icon">▣</div><h3>No data yet</h3><p class="muted">Add a file or folder from this laptop. Then attach it to a machine as Inputs.</p><button class="btn primary" id="data-add-empty">＋ Add data</button></div>`}</div>
    <div class="card dropzone" id="data-dropzone"><div class="dropzone-inner"><div class="drop-icon">⇩</div><b>Drop a file or folder here</b><span class="muted tiny">Or use ＋ Add data to pick files from your laptop. Data stays in the library on this laptop.</span></div></div>
    <div class="data-foot spread"><span class="mono tiny">${fmt(res.total)} total in the library · ${fmt(res.free)} free on this laptop</span><span class="muted tiny">Deleting an item removes the copy in Orbit's library. Files already on a machine are not touched.</span></div>
  </div>`
  bindMenuCloser()
  const openAdd = () => addData()
  const addBtn = main.querySelector('#data-add'); if (addBtn) addBtn.onclick = openAdd
  const addEmpty = main.querySelector('#data-add-empty'); if (addEmpty) addEmpty.onclick = openAdd
  const page = main.querySelector('#data-page')
  wireMenus(page, {
    attach: id => { const it = items.find(x => x.id === id); if (it) attachDialog(it, ms, async () => { if (document.getElementById('data-page')) await renderData() }) },
    rename: id => { const it = items.find(x => x.id === id); if (it) renameDialog(it) },
    delete: id => { const it = items.find(x => x.id === id); if (it) deleteItem(it) },
  })
  page.querySelectorAll('[data-detach]').forEach(btn => btn.onclick = async e => {
    e.stopPropagation()
    const mid = btn.dataset.detach, itemId = btn.dataset.item
    const m = ms.find(x => x.id === mid)
    try {
      await api(`${D}/${itemId}/attach/${mid}`, undefined, 'DELETE')
      toast(`Detached from ${m ? m.name : 'machine'}`); refreshState()
      if (document.getElementById('data-page')) await renderData()
    } catch (err) { toast(err.message, 'bad') }
  })
  const zone = page.querySelector('#data-dropzone')
  zone.addEventListener('dragover', e => { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; zone.classList.add('over') })
  zone.addEventListener('dragleave', e => { if (!zone.contains(e.relatedTarget)) zone.classList.remove('over') })
  zone.addEventListener('drop', async e => {
    e.preventDefault(); zone.classList.remove('over')
    if (!e.dataTransfer?.items?.length && !e.dataTransfer?.files?.length) return
    try {
      const collected = await collectDrop(e.dataTransfer)
      if (collected.list.length) addData(collected)
    } catch (err) { toast(err.message || 'Could not read the dropped files.', 'bad') }
  })
}

async function deleteItem(it) {
  if (!await ask('Delete data', `Delete “${esc(it.name)}”? This removes the copy in Orbit's library. Files already on a machine are not touched.`, 'Delete')) return
  try {
    await api(`${D}/${it.id}`, undefined, 'DELETE')
    toast('Data item deleted'); refreshState()
    if (document.getElementById('data-page')) await renderData()
  } catch (e) { toast(e.message, 'bad') }
}

async function renameDialog(it) {
  modal('Rename data', `<label>Name<input name="name" required value="${esc(it.name)}"></label><label>Description<input name="description" value="${esc(it.description || '')}" placeholder="Optional"></label>`, async fd => {
    const name = String(fd.get('name') || '').trim(); if (!name) throw new Error('Enter a name.')
    await api(`${D}/${it.id}`, { name, description: String(fd.get('description') || '') }, 'PATCH')
    toast('Data renamed'); refreshState()
    if (document.getElementById('data-page')) await renderData()
  }, { saveText: 'Rename' })
}

async function attachDialog(it, ms, reload) {
  const attached = it.machine_ids || []
  modal('Attach to machines', `<p class="muted tiny">Attached data is copied into the machine's work folder and shown as Inputs on the desktop. Uncheck a machine to detach it.</p>
    <div class="check-list">${ms.length ? ms.map(m => `<label class="check-row"><input type="checkbox" name="mid" value="${esc(m.id)}" ${attached.includes(m.id) ? 'checked' : ''}> <span>${esc(m.name)}</span><span class="muted tiny">${esc(m.provider)} · ${esc(m.grp || 'Default')}</span></label>`).join('') : '<span class="muted">No machines yet. Create a machine first.</span>'}</div>
    <p class="muted tiny">Attaching copies changed files now to running machines. On SSH machines, changed files are copied when you restart.</p>`, async fd => {
    const want = fd.getAll('mid')
    const removed = attached.filter(id => !want.includes(id))
    try {
      for (const mid of removed) await api(`${D}/${it.id}/attach/${mid}`, undefined, 'DELETE')
      if (want.length) await api(`${D}/${it.id}/attach`, { machine_ids: want })
    } catch (e) { throw e }
    toast(want.length ? `Attached to ${want.length} machine${want.length === 1 ? '' : 's'}` : 'Detached from all machines')
    refreshState(); await reload()
  }, { saveText: 'Save' })
}

// ---------------------------------------------------------------- add data dialog
async function collectDrop(dt) {
  const list = []
  const entries = []
  if (dt.items) { for (const item of dt.items) { const en = item.webkitGetAsEntry?.(); if (en) entries.push(en) } }
  if (!entries.length && dt.files) { for (const f of dt.files) list.push({ file: f, path: f.name }); return { list, isFolder: false } }
  let hadDir = false
  async function walk(entry, prefix) {
    if (entry.isFile) {
      const file = await new Promise((res, rej) => entry.file(res, rej))
      list.push({ file, path: prefix ? `${prefix}/${file.name}` : file.name })
      return
    }
    hadDir = true
    const reader = entry.createReader(), batch = []
    while (true) {
      const part = await new Promise((res, rej) => reader.readEntries(res, rej))
      if (!part.length) break
      batch.push(...part)
    }
    for (const child of batch) await walk(child, prefix ? `${prefix}/${entry.name}` : entry.name)
  }
  for (const en of entries) await walk(en, '')
  if (hadDir) {
    const tops = new Set(list.map(x => x.path.split('/')[0]))
    if (tops.size === 1 && list.every(x => x.path.includes('/'))) for (const x of list) x.path = x.path.slice(x.path.indexOf('/') + 1)
  }
  return { list, isFolder: hadDir || list.length > 1, folderName: hadDir ? entries[0]?.name : '' }
}

function normalizePicked(files, fromFolder) {
  const list = [...files].map(f => ({ file: f, path: fromFolder ? (f.webkitRelativePath || f.name) : f.name }))
  let folderName = ''
  if (fromFolder) {
    folderName = (list[0]?.path || '').split('/')[0] || ''
    for (const x of list) x.path = x.path.includes('/') ? x.path.slice(x.path.indexOf('/') + 1) : x.path
  }
  return { list, isFolder: fromFolder || list.length > 1, folderName }
}

export async function addData(initial = null) {
  let selected = initial?.list ? initial.list.map(x => ({ ...x })) : []
  let isFolder = !!initial?.isFolder
  let defaultName = initial?.folderName || initial?.name || ''
  let defaultDesc = initial?.description || ''
  const html = `<div class="form-section"><h4>Files</h4>
      <div class="dropzone small" id="add-data-drop"><div class="dropzone-inner"><div class="drop-icon">⇩</div><b>Drop a file or folder here</b><span class="muted tiny">or choose from this laptop</span>
        <div class="btn-row"><button type="button" class="btn small" id="add-pick-files">Choose files…</button><button type="button" class="btn small" id="add-pick-folder">Choose folder…</button></div></div></div>
      <input type="file" id="add-data-files" multiple hidden><input type="file" id="add-data-folder" webkitdirectory hidden>
      <div id="add-data-summary" class="muted tiny selection-summary">No files chosen yet.</div>
    </div>
    <div class="form-grid"><label>Name<input name="name" id="add-data-name" required value="${esc(defaultName)}" placeholder="Dataset or model name"></label><label>Description<input name="description" id="add-data-desc" value="${esc(defaultDesc)}" placeholder="Optional"></label></div>
    <div class="progress-wrap hidden" id="add-data-progress"><div class="progress"><div class="progress-bar" id="add-data-bar" style="width:2%"></div></div><span class="mono tiny" id="add-data-progress-text">Copying into the library…</span></div>
    <p class="muted tiny">Orbit copies the files into its library on this laptop. Attach the item to machines from the Data page. On SSH machines, changed files are copied when you restart the machine.</p>`
  const form = modal('Add data', html, async (fd) => {
    if (!selected.length) throw new Error('Choose a file or folder first.')
    const name = String(fd.get('name') || '').trim(); if (!name) throw new Error('Enter a name.')
    const description = String(fd.get('description') || '').trim()
    const data = new FormData()
    data.append('name', name); data.append('description', description)
    for (const x of selected) {
      let rel = x.path || x.file.name
      if (isFolder) rel = rel.startsWith('./') ? rel : './' + rel
      data.append('file', x.file, x.file.name)
      data.append('path', rel)
    }
    const box = form.querySelector('#add-data-progress'), bar = form.querySelector('#add-data-bar'), text = form.querySelector('#add-data-progress-text')
    box.classList.remove('hidden')
    await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest()
      xhr.open('POST', D)
      xhr.upload.onprogress = ev => {
        if (ev.lengthComputable) { const pct = Math.min(99, ev.loaded / ev.total * 100); bar.style.width = `${pct}%`; text.textContent = `Copying ${fmt(ev.loaded)} / ${fmt(ev.total)}…` }
      }
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) { bar.style.width = '100%'; text.textContent = 'Added to the library'; resolve() }
        else { let msg = `Could not add data (${xhr.status}).`; try { const d = JSON.parse(xhr.responseText); if (d.detail) msg = typeof d.detail === 'string' ? d.detail : JSON.stringify(d.detail) } catch (e) {} reject(new Error(msg)) }
      }
      xhr.onerror = () => reject(new Error('Upload failed. Check that Orbit is still running.'))
      xhr.send(data)
    })
    toast(`Added ${name} to the library`); refreshState()
    if (document.getElementById('data-page')) await renderData()
  }, { saveText: 'Add to library', wide: true, onOpen: f => wireAddDataForm(f) })

  function wireAddDataForm(f) {
    const drop = f.querySelector('#add-data-drop'), filesInput = f.querySelector('#add-data-files'), folderInput = f.querySelector('#add-data-folder'),
      nameInput = f.querySelector('#add-data-name'), descInput = f.querySelector('#add-data-desc'), summary = f.querySelector('#add-data-summary')
    const setSelected = (col) => {
      selected = col.list; isFolder = col.isFolder || selected.length > 1
      if (col.folderName) defaultName = col.folderName
      else if (!initial?.name && selected.length === 1) defaultName = selected[0].file.name
      else if (!initial?.name && selected.length > 1 && !isFolder) defaultName = 'data'
      if (!nameInput.value.trim() || nameInput.dataset.auto !== '0') { nameInput.value = defaultName || (selected[0]?.path.split('/')[0] || '') ; nameInput.dataset.auto = '1' }
      if (initial?.description && !descInput.value) descInput.value = initial.description
      const total = selected.reduce((a, x) => a + x.file.size, 0)
      summary.textContent = selected.length ? `${selected.length} file${selected.length === 1 ? '' : 's'} · ${fmt(total)}${isFolder ? ' · saved as a folder' : ''}${total > 2 * 1024 ** 3 ? ' · Large copy; this can take a while.' : ''}` : 'No files chosen yet.'
    }
    if (selected.length) { defaultName = initial?.folderName || initial?.name || (selected.length === 1 ? selected[0].file.name : 'data'); nameInput.value = defaultName; setSelected({ list: selected, isFolder, folderName: initial?.folderName || '' }) }
    nameInput.addEventListener('input', () => { nameInput.dataset.auto = '0' })
    f.querySelector('#add-pick-files').onclick = () => filesInput.click()
    f.querySelector('#add-pick-folder').onclick = () => folderInput.click()
    filesInput.onchange = () => { const files = filesInput.files; if (files?.length) setSelected(normalizePicked(files, false)); filesInput.value = '' }
    folderInput.onchange = () => { const files = folderInput.files; if (files?.length) setSelected(normalizePicked(files, true)); folderInput.value = '' }
    drop.addEventListener('dragover', e => { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; drop.classList.add('over') })
    drop.addEventListener('dragleave', e => { if (!drop.contains(e.relatedTarget)) drop.classList.remove('over') })
    drop.addEventListener('drop', async e => {
      e.preventDefault(); drop.classList.remove('over')
      if (!e.dataTransfer?.items?.length && !e.dataTransfer?.files?.length) return
      try {
        const col = await collectDrop(e.dataTransfer)
        if (col.list.length) { defaultName = col.folderName || (col.list.length === 1 ? col.list[0].path.split('/').pop() : 'data'); nameInput.value = defaultName; nameInput.dataset.auto = '1'; setSelected(col) }
      } catch (err) { toast(err.message || 'Could not read the dropped files.', 'bad') }
    })
  }
  return form
}
