// Work tabs: Terminal, Files, Scripts and Monitor.
import { api, esc, fmt, date, duration, modal, ask, toast, spark, followJob, refreshState, notifyDesktop, sleep } from './ui.js'

// ------------------------------------------------------------------ Terminal
export function mountTerminal({ m, root, on }) {
  root.innerHTML = `<div class="term-pane">
    <div class="term-toolbar"><span class="muted tiny">Terminal on ${esc(m.name)} · each tab is its own shell</span><span class="spacer"></span>
      <button class="btn small" id="term-clear" title="Clear the screen (⌘K)">Clear ⌘K</button>
      <button class="btn small" id="term-dec" aria-label="Decrease font size">A−</button><span class="mono tiny" id="term-size">13</span><button class="btn small" id="term-inc" aria-label="Increase font size">A+</button>
    </div>
    <div class="term-host-wrap"><div class="term-host" id="term-host"></div><div class="term-overlay" id="term-overlay">Connecting…</div></div>
  </div>`
  if (!window.Terminal || !window.FitAddon) {
    root.querySelector('#term-host').innerHTML = '<p class="bad-text">The vendored terminal library did not load.</p>'
    return () => {}
  }
  let dead = false, ws = null, reconnectTimer = null, fontSize = 13
  const host = root.querySelector('#term-host'), overlay = root.querySelector('#term-overlay')
  const term = new window.Terminal({
    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize, cursorBlink: true, scrollback: 4000,
    theme: { background: '#0a0e14', foreground: '#e8eef7', cursor: '#58a6ff', selectionBackground: '#26364e', black: '#0a0e14', red: '#f0576b', green: '#3fd68c', yellow: '#f5a524', blue: '#58a6ff', magenta: '#a371f7', cyan: '#58a6ff', white: '#e8eef7', brightBlack: '#8492a8' },
  })
  const fit = new window.FitAddon.FitAddon()
  term.loadAddon(fit)
  term.open(host)
  const doFit = () => { try { fit.fit() } catch (e) {} }
  const resize = () => { doFit(); if (ws?.readyState === 1) ws.send(JSON.stringify({ type: 'resize', cols: term.cols, rows: term.rows })) }
  const showOverlay = text => { if (!overlay) return; overlay.textContent = text; overlay.classList.toggle('hidden', !text) }
  const wsProto = location.protocol === 'https:' ? 'wss:' : 'ws:'
  function connect() {
    if (dead) return
    showOverlay('Connecting…')
    let sock
    try { sock = new WebSocket(`${wsProto}//${location.host}/ws/term/${encodeURIComponent(m.id)}`) } catch (e) { showOverlay('Reconnecting…'); reconnectTimer = setTimeout(connect, 2000); return }
    ws = sock
    sock.onopen = () => { if (dead || ws !== sock) return; showOverlay(''); resize(); term.focus() }
    sock.onmessage = ev => {
      if (dead || ws !== sock) return
      let msg; try { msg = JSON.parse(ev.data) } catch (e) { return }
      if (msg.type === 'out') term.write(msg.data || '')
      else if (msg.type === 'exit') term.writeln(`\r\n\x1b[90m[process exited with code ${msg.code}]\x1b[0m`)
    }
    sock.onerror = () => { try { sock.close() } catch (e) {} }
    sock.onclose = () => {
      if (dead || ws !== sock) return
      ws = null; showOverlay('Reconnecting…')
      reconnectTimer = setTimeout(connect, 2000)
    }
  }
  term.onData(data => { if (ws?.readyState === 1) ws.send(JSON.stringify({ type: 'in', data })) })
  term.onResize(({ cols, rows }) => { if (ws?.readyState === 1) ws.send(JSON.stringify({ type: 'resize', cols, rows })) })
  root.querySelector('#term-clear').onclick = () => term.clear()
  root.querySelector('#term-inc').onclick = () => { fontSize = Math.min(24, fontSize + 1); term.options.fontSize = fontSize; root.querySelector('#term-size').textContent = fontSize; resize() }
  root.querySelector('#term-dec').onclick = () => { fontSize = Math.max(9, fontSize - 1); term.options.fontSize = fontSize; root.querySelector('#term-size').textContent = fontSize; resize() }
  // Cmd/K clears the terminal while focused in this tab; capture so the global palette does not open.
  const keyHandler = e => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); e.stopImmediatePropagation(); term.clear() }
  }
  document.addEventListener('keydown', keyHandler, true)
  on(window, 'resize', resize)
  on(window, 'orbit:focus-terminal', () => term.focus())
  const ro = new ResizeObserver(() => doFit())
  ro.observe(host)
  setTimeout(() => { doFit(); connect() }, 30)
  return () => {
    dead = true; clearTimeout(reconnectTimer); document.removeEventListener('keydown', keyHandler, true)
    try { ro.disconnect() } catch (e) {}
    if (ws) { try { ws.onclose = null; ws.close() } catch (e) {} ws = null }
    try { term.dispose() } catch (e) {}
  }
}

// ------------------------------------------------------------------ Files
const joinPath = (a, b) => { if (!a || a === '.') return b; return a.endsWith('/') ? a + b : `${a}/${b}` }
const stripSlash = p => String(p || '').replace(/\/+$/, '') || '/'
const parentPath = p => {
  p = stripSlash(p)
  if (p === '/' || p === '.' || p === '~') return p === '/' ? '/' : '~'
  const i = p.lastIndexOf('/')
  if (i < 0) return '.'
  if (i === 0) return '/'
  if (p.startsWith('~/') && i === 1) return '~'
  return p.slice(0, i)
}
const baseName = p => { p = stripSlash(p); if (p === '/') return '/'; return p.split('/').pop() || p }
const insidePath = (p, base) => { p = stripSlash(p); base = stripSlash(base); return p === base || p.startsWith(base + '/') }
const encodePath = p => encodeURIComponent(p)

function fileIcon(e) {
  if (e.kind === 'folder') return '▣'
  const name = (e.name || '').toLowerCase()
  if (e.is_image || /\.(png|jpe?g|gif|webp|bmp|svg)$/.test(name)) return '▧'
  if (/\.(py|js|ts|json|yaml|yml|toml|sh|css|html|xml|c|cpp|h|rs|go|java)$/.test(name)) return '{}'
  if (/\.(md|txt|csv|log|tex|ini|cfg|conf)$/.test(name)) return '▤'
  if (/\.(zip|tar|gz|tgz|xz|7z)$/.test(name)) return '▦'
  return '▢'
}

export function mountFiles({ m, root, on }) {
  const storeKey = `orbit.path.${m.id}`
  let workRoot = m.work_dir && m.work_dir !== '.' ? stripSlash(m.work_dir) : ''
  let cwd = stripSlash(localStorage.getItem(storeKey) || workRoot || '~')
  let entries = [], selected = null, readOnly = false, loading = false, treeRoot = null, progressTimer = null
  root.innerHTML = `<div class="tab-pane files-pane" id="files-pane">
    <div class="files-toolbar"><div class="breadcrumbs" id="file-crumbs"></div><span class="spacer"></span>
      <div class="btn-row wrap">
        <button class="btn small" id="file-up">Up</button><button class="btn small" id="file-newfolder">New folder</button><button class="btn small" id="file-upload">Upload</button>
        <button class="btn small" id="file-download">Download</button><button class="btn small" id="file-rename">Rename</button><button class="btn small danger" id="file-delete">Delete</button><button class="btn small" id="file-preview">Preview</button>
      </div>
    </div>
    <div class="progress-wrap hidden" id="file-progress"><div class="progress"><div class="progress-bar" id="file-progress-bar" style="width:0%"></div></div><span class="mono tiny" id="file-progress-text"></span></div>
    <div class="files-layout"><div class="tree-pane card"><div class="muted tiny tree-title">Folders</div><div id="file-tree" class="file-tree"></div></div>
      <div class="list-pane card"><div class="spread"><span id="file-location" class="mono tiny muted"></span><span id="readonly-chip" class="chip warn-chip hidden">🔒 Inputs · read-only</span></div>
        <input type="file" id="file-input" multiple hidden><div id="file-list" class="file-list">Loading…</div></div></div>
    <div class="drop-hint muted tiny">Tip: drag files from your laptop onto this list to upload them into the current folder. Downloads go to the exports folder on your laptop.</div>
  </div>`
  const q = sel => root.querySelector(sel)
  const inputsPath = () => workRoot ? (workRoot === '/' ? '/inputs' : workRoot + '/inputs') : '/inputs'

  function setProgress(pct, text) {
    const wrap = q('#file-progress'); if (!wrap) return
    clearTimeout(progressTimer)
    wrap.classList.remove('hidden')
    q('#file-progress-bar').style.width = `${Math.max(0, Math.min(100, pct))}%`
    q('#file-progress-text').textContent = text || ''
  }
  function hideProgress(delay = 0) {
    if (!delay) { q('#file-progress')?.classList.add('hidden'); return }
    clearTimeout(progressTimer); progressTimer = setTimeout(() => q('#file-progress')?.classList.add('hidden'), delay)
  }

  function renderCrumbs() {
    const parts = []
    if (cwd.startsWith('/')) {
      parts.push({ label: '/', path: '/' })
      let acc = ''
      for (const seg of cwd.split('/').filter(Boolean)) { acc += '/' + seg; parts.push({ label: seg, path: acc }) }
    } else if (cwd.startsWith('~/')) {
      parts.push({ label: '~', path: '~' }); let acc = '~'
      for (const seg of cwd.slice(2).split('/').filter(Boolean)) { acc += '/' + seg; parts.push({ label: seg, path: acc }) }
    } else if (cwd === '~') parts.push({ label: '~', path: '~' })
    else if (cwd === '.' || !cwd) parts.push({ label: 'work folder', path: '.' })
    else parts.push({ label: cwd, path: cwd })
    q('#file-crumbs').innerHTML = parts.map((p, i) => `<button class="crumb" data-crumb="${esc(p.path)}">${esc(p.label)}</button>${i < parts.length - 1 ? '<span class="crumb-sep">/</span>' : ''}`).join('')
    q('#file-crumbs').querySelectorAll('[data-crumb]').forEach(b => b.onclick = () => navigate(b.dataset.crumb))
  }

  function updateButtons() {
    const ro = readOnly, sel = selected
    q('#file-newfolder').disabled = ro; q('#file-upload').disabled = ro
    q('#file-up').disabled = cwd === '/' || cwd === '.' || cwd === '~'
    q('#file-download').disabled = !sel || sel.kind === 'folder'
    q('#file-rename').disabled = ro || !sel
    q('#file-delete').disabled = ro || !sel
    q('#file-preview').disabled = !sel || sel.kind === 'folder'
  }

  function select(path) {
    selected = entries.find(e => e.path === path) || null
    root.querySelectorAll('.file-row').forEach(r => r.classList.toggle('selected', r.dataset.path === path))
    updateButtons()
  }

  function closeMenus() { root.querySelectorAll('.row-menu.open').forEach(m => m.classList.remove('open')) }

  function renderList() {
    const ro = readOnly
    q('#readonly-chip').classList.toggle('hidden', !ro)
    if (!entries.length) { q('#file-list').innerHTML = '<p class="muted empty-folder">This folder is empty. Use Upload or drag files here.</p>'; updateButtons(); return }
    q('#file-list').innerHTML = `<div class="file-row file-head"><span></span><span>Name</span><span>Size</span><span>Modified</span><span></span></div>` + entries.map(e => {
      const isInputs = e.kind === 'folder' && stripSlash(e.path) === inputsPath()
      const chip = (ro || isInputs) ? '<span class="chip warn-chip tiny">Inputs</span>' : ''
      const lock = (ro || isInputs) ? '<span title="Read-only">🔒</span>' : ''
      return `<div class="file-row" data-path="${esc(e.path)}" data-kind="${esc(e.kind)}" tabindex="0">
        <span class="file-ico">${fileIcon(e)}</span>
        <span class="file-name"><span class="nm">${esc(e.name)}</span> ${chip} ${lock}</span>
        <span class="mono tiny muted">${e.kind === 'folder' ? '—' : fmt(e.size)}</span>
        <span class="tiny muted">${esc(date(e.mtime))}</span>
        <span class="file-more-cell">${e.kind === 'file' ? `<button class="icon row-more" data-more="${esc(e.path)}" title="File actions" aria-label="File actions">⋯</button>
          <div class="row-menu" data-menu="${esc(e.path)}"><button data-menu-act="download">Download to laptop</button><button data-menu-act="library">Save to library</button><button data-menu-act="attach">Attach to machine…</button></div>` : ''}</span>
      </div>`
    }).join('')
    const list = q('#file-list')
    list.querySelectorAll('.file-row:not(.file-head)').forEach(row => {
      const entry = entries.find(e => e.path === row.dataset.path)
      row.onclick = e => { if (e.target.closest('.row-more, .row-menu')) return; select(row.dataset.path) }
      row.ondblclick = e => { if (e.target.closest('.row-more, .row-menu')) return; if (entry.kind === 'folder') navigate(entry.path); else preview(entry) }
      row.onkeydown = e => { if (e.key === 'Enter') { if (entry.kind === 'folder') navigate(entry.path); else preview(entry) } }
      const more = row.querySelector('.row-more')
      if (more) more.onclick = e => { e.stopPropagation(); const menu = row.querySelector('.row-menu'); const was = menu.classList.contains('open'); closeMenus(); if (!was) { select(entry.path); menu.classList.add('open') } }
    })
    list.querySelectorAll('[data-menu-act]').forEach(b => b.onclick = e => {
      e.stopPropagation(); const menu = b.closest('.row-menu'); const entry = entries.find(x => x.path === menu.dataset.menu); closeMenus()
      if (!entry) return
      if (b.dataset.menuAct === 'download') downloadEntry(entry)
      else if (b.dataset.menuAct === 'library') libraryDialog(entry)
      else attachDialog(entry)
    })
    if (selected) { const again = entries.find(e => e.path === selected.path); selected = again || null; if (selected) root.querySelector(`.file-row[data-path="${CSS.escape(selected.path)}"]`)?.classList.add('selected') }
    updateButtons()
  }

  function entryUrl(entry, extra = '') { return `/api/machines/${encodeURIComponent(m.id)}/file?path=${encodePath(entry.path)}${extra}` }

  async function downloadEntry(entry) {
    try {
      setProgress(0, `Downloading ${entry.name}…`)
      const res = await fetch(entryUrl(entry, '&download=1'))
      if (!res.ok) { let msg = `Download failed (${res.status}).`; try { msg = (await res.json()).detail || msg } catch (e) {} throw new Error(msg) }
      const total = Number(res.headers.get('content-length') || entry.size || 0)
      const reader = res.body.getReader(), chunks = []
      let got = 0
      while (true) {
        const { done, value } = await reader.read(); if (done) break
        chunks.push(value); got += value.length
        setProgress(total ? Math.min(99, got / total * 100) : 50, `${fmt(got)} / ${fmt(total)} · ${entry.name}`)
      }
      const blob = new Blob(chunks), url = URL.createObjectURL(blob), a = document.createElement('a')
      a.href = url; a.download = entry.name; document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 3000)
      setProgress(100, `Downloaded · also saved in exports/`)
      toast('Downloaded to your laptop and saved in exports/')
      hideProgress(1300)
    } catch (e) { hideProgress(); toast(e.message, 'bad') }
  }

  async function libraryDialog(entry) {
    modal('Save to library', `<label>Name<input name="name" required value="${esc(entry.name)}"></label><p class="muted tiny">Copies this file into the Data page on your laptop.</p>`, async fd => {
      const name = String(fd.get('name') || '').trim(); if (!name) throw new Error('Enter a name.')
      await api(`/api/machines/${m.id}/file/save-to-library`, { path: entry.path, name })
      toast('Saved to the Data page'); refreshState()
    }, { saveText: 'Save to library' })
  }

  async function attachDialog(entry) {
    let machines = []
    try { machines = await api('/api/machines') } catch (e) { toast(e.message, 'bad'); return }
    modal('Save and attach to machine', `<label>Name in the Data page<input name="name" required value="${esc(entry.name)}"></label>
      <p class="muted tiny">Orbit copies this file into the library, then attaches it to the machines you choose as inputs.</p>
      <div class="check-list">${machines.map(x => `<label class="check-row"><input type="checkbox" name="machine_id" value="${esc(x.id)}" ${x.id === m.id ? 'checked' : ''}> ${esc(x.name)} <span class="muted tiny">${esc(x.provider)}</span></label>`).join('') || '<span class="muted">No machines yet.</span>'}</div>`, async (fd) => {
      const ids = fd.getAll('machine_id'); if (!ids.length) throw new Error('Choose at least one machine.')
      const name = String(fd.get('name') || '').trim(); if (!name) throw new Error('Enter a name.')
      const item = await api(`/api/machines/${m.id}/file/save-to-library`, { path: entry.path, name })
      await api(`/api/data/${item.id}/attach`, { machine_ids: ids })
      toast(`Saved to Data and attached to ${ids.length} machine${ids.length === 1 ? '' : 's'}`); refreshState()
    }, { saveText: 'Save and attach' })
  }

  async function preview(entry) {
    if (entry.kind !== 'file') return
    if (entry.is_image) {
      modal(entry.name, `<div class="preview-image"><img src="${entryUrl(entry, '&raw=1')}" alt="${esc(entry.name)}"></div>`, null, { wide: true, hideSave: true, cancelText: 'Close' })
      return
    }
    try {
      const data = await api(entryUrl(entry))
      if (data.is_image) { modal(entry.name, `<div class="preview-image"><img src="${entryUrl(entry, '&raw=1')}" alt="${esc(entry.name)}"></div>`, null, { wide: true, hideSave: true, cancelText: 'Close' }); return }
      if (data.binary) {
        modal(entry.name, `<p class="muted">This file is not text or an image, so it cannot be previewed here. Use Download to save a copy to your laptop.</p><p class="mono tiny muted">${fmt(entry.size)}</p>`, null, { hideSave: true, cancelText: 'Close' })
        return
      }
      modal(entry.name, `<textarea class="code-editor preview-editor" id="preview-text" spellcheck="false" ${readOnly ? 'readonly' : ''}>${esc(data.content || '')}</textarea><p class="muted tiny">${readOnly ? 'Inputs are read-only. Use Download to save a copy.' : 'Edit the text and press Save.'}</p>`, async (fd, form) => {
        if (readOnly) throw new Error('Inputs are read-only.')
        const text = form.querySelector('#preview-text').value
        await api(entryUrl(entry), { content: text }, 'PUT')
        toast('File saved'); await loadDir(); loadTreeActive()
      }, { wide: true, hideSave: readOnly, cancelText: 'Close', saveText: 'Save' })
    } catch (e) { toast(e.message, 'bad') }
  }

  // ------------------------------------------------------------- tree
  function treeNode(path, label, isRoot = false) {
    const el = document.createElement('div'); el.className = 'tree-node'
    el.innerHTML = `<div class="tree-row" data-tree-path="${esc(path)}"><button class="tree-toggle" aria-label="Expand">▸</button><span class="tree-label" title="${esc(path)}">${esc(label)}</span></div><div class="tree-children hidden"></div>`
    el.dataset.path = path; el.dataset.loaded = '0'
    const toggle = el.querySelector('.tree-toggle'), children = el.querySelector('.tree-children')
    const expand = async (forceOpen) => {
      const open = forceOpen === true || children.classList.contains('hidden')
      if (!open) { children.classList.add('hidden'); toggle.textContent = '▸'; return }
      children.classList.remove('hidden'); toggle.textContent = '▾'
      if (el.dataset.loaded === '1') return
      try {
        const res = await api(`/api/machines/${m.id}/files?path=${encodePath(path)}`)
        const folders = (res.entries || []).filter(e => e.kind === 'folder')
        children.innerHTML = ''
        if (!folders.length) children.innerHTML = '<div class="tree-empty muted tiny">No folders</div>'
        for (const f of folders) children.append(treeNode(f.path, f.name))
        el.dataset.loaded = '1'
      } catch (e) { children.innerHTML = `<div class="tree-empty bad-text tiny">${esc(e.message)}</div>` }
    }
    toggle.onclick = e => { e.stopPropagation(); expand() }
    el.querySelector('.tree-label').onclick = () => navigate(path)
    el._expand = expand
    return el
  }

  async function initTree() {
    const holder = q('#file-tree'); holder.innerHTML = ''
    if (!workRoot) return
    treeRoot = treeNode(workRoot, baseName(workRoot) || workRoot, true)
    holder.append(treeRoot)
    const cwdInside = insidePath(cwd, workRoot)
    if (cwdInside && cwd !== workRoot) {
      // Open the path from the work folder down to the current folder.
      const rel = stripSlash(cwd).slice(stripSlash(workRoot).length).split('/').filter(Boolean)
      let node = treeRoot
      await node._expand(true)
      let path = workRoot
      for (const seg of rel) {
        path = joinPath(path, seg)
        const next = node.querySelector(`.tree-row[data-tree-path="${CSS.escape(path)}"]`)?.closest('.tree-node')
        if (!next) break
        await next._expand(true); node = next
      }
    } else await treeRoot._expand(true)
    loadTreeActive()
  }

  function loadTreeActive() {
    root.querySelectorAll('.tree-row').forEach(r => r.classList.toggle('active', stripSlash(r.dataset.treePath) === cwd))
  }

  async function loadDir() {
    if (loading) return
    loading = true
    try {
      const res = await api(`/api/machines/${m.id}/files?path=${encodePath(cwd)}`)
      const returned = stripSlash(res.path || cwd)
      if (returned !== cwd && (cwd === m.work_dir || cwd === stripSlash(m.work_dir || ''))) {
        cwd = returned; workRoot = returned; localStorage.setItem(storeKey, cwd); renderCrumbs()
      }
      if (!workRoot) { workRoot = returned; initTree() } else loadTreeActive()
      entries = res.entries || []
      if (selected) selected = entries.find(e => e.path === selected.path) || null
      readOnly = insidePath(returned, inputsPath()) || insidePath(cwd, inputsPath())
      q('#file-location').textContent = returned
      renderCrumbs(); renderList()
    } catch (e) {
      q('#file-list').innerHTML = `<p class="bad-text">${esc(e.message)}</p>`
    }
    loading = false
  }

  async function navigate(path) {
    if (!path) return
    closeMenus()
    cwd = stripSlash(path); selected = null; localStorage.setItem(storeKey, cwd)
    renderCrumbs(); updateButtons()
    await loadDir()
  }

  // ------------------------------------------------------------- file operations
  function uploadFile(file) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest(), fd = new FormData()
      fd.append('file', file, file.name)
      xhr.open('POST', `/api/machines/${encodeURIComponent(m.id)}/upload?path=${encodePath(cwd)}`)
      xhr.upload.onprogress = ev => { if (ev.lengthComputable) setProgress(ev.loaded / ev.total * 100, `${fmt(ev.loaded)} / ${fmt(ev.total)} · ${file.name}`) }
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) resolve()
        else { let msg = `Upload failed (${xhr.status}).`; try { const d = JSON.parse(xhr.responseText); msg = d.detail || d.error || msg } catch (e) {} reject(new Error(msg)) }
      }
      xhr.onerror = () => reject(new Error('Upload failed. Check the machine connection.'))
      xhr.send(fd)
    })
  }
  async function uploadFiles(fileList) {
    if (readOnly) { toast('Inputs are read-only.', 'bad'); return }
    const files = [...fileList]
    if (!files.length) return
    try {
      for (const file of files) await uploadFile(file)
      setProgress(100, 'Upload complete')
      toast(files.length === 1 ? `Uploaded ${files[0].name}` : `Uploaded ${files.length} files`)
      await loadDir(); hideProgress(1000)
    } catch (e) { hideProgress(); toast(e.message, 'bad'); loadDir() }
  }

  q('#file-up').onclick = () => navigate(parentPath(cwd))
  q('#file-newfolder').onclick = () => {
    if (readOnly) return
    modal('New folder', `<label>Folder name<input name="name" required placeholder="models"></label>`, async fd => {
      const name = String(fd.get('name') || '').trim(); if (!name || name.includes('/') || name === '..' || name === '.') throw new Error('Enter a folder name without slashes.')
      await api(`/api/machines/${m.id}/mkdir`, { path: joinPath(cwd, name) })
      toast('Folder created'); await loadDir(); initTree()
    }, { saveText: 'Create folder' })
  }
  q('#file-upload').onclick = () => { if (readOnly) { toast('Inputs are read-only.', 'bad'); return } q('#file-input').click() }
  q('#file-input').onchange = e => { const files = e.target.files; e.target.value = ''; uploadFiles(files) }
  q('#file-download').onclick = () => { if (selected?.kind === 'file') downloadEntry(selected) }
  q('#file-preview').onclick = () => { if (selected?.kind === 'file') preview(selected) }
  q('#file-rename').onclick = () => {
    if (!selected || readOnly) return
    const entry = selected
    modal('Rename', `<label>New name<input name="name" required value="${esc(entry.name)}"></label>`, async fd => {
      const name = String(fd.get('name') || '').trim(); if (!name || name.includes('/') || name === '..' || name === '.') throw new Error('Enter a name without slashes.')
      const dst = joinPath(parentPath(entry.path) === entry.path ? '.' : parentPath(entry.path), name)
      await api(`/api/machines/${m.id}/rename`, { from: entry.path, to: dst })
      selected = null; toast('Renamed'); await loadDir(); loadTreeActive()
    }, { saveText: 'Rename' })
  }
  q('#file-delete').onclick = async () => {
    if (!selected || readOnly) return
    const entry = selected
    if (!await ask('Delete', `Delete “${esc(entry.name)}” from this machine? This cannot be undone.`, 'Delete')) return
    try { await api(`/api/machines/${m.id}/file?path=${encodePath(entry.path)}`, undefined, 'DELETE'); selected = null; toast('Deleted'); await loadDir(); loadTreeActive() }
    catch (e) { toast(e.message, 'bad') }
  }

  // Drag and drop anywhere in the tab.
  const pane = q('#files-pane')
  pane.addEventListener('dragover', e => { if (readOnly) return; e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; pane.classList.add('dragging') })
  pane.addEventListener('dragleave', e => { if (!pane.contains(e.relatedTarget)) pane.classList.remove('dragging') })
  pane.addEventListener('drop', e => {
    pane.classList.remove('dragging')
    if (readOnly) { e.preventDefault(); toast('Inputs are read-only.', 'bad'); return }
    if (!e.dataTransfer?.files?.length) return
    e.preventDefault(); uploadFiles(e.dataTransfer.files)
  })
  const docClick = e => { if (!e.target.closest('.row-more, .row-menu')) closeMenus() }
  document.addEventListener('click', docClick)
  const cleanup = () => { clearTimeout(progressTimer); document.removeEventListener('click', docClick) }

  renderCrumbs(); updateButtons(); loadDir().then(initTree)
  return cleanup
}

// ------------------------------------------------------------------ Scripts
export function mountScripts({ m, root, on }) {
  let scripts = [], selectedId = null, job = null, dead = false, dirty = false
  root.innerHTML = `<div class="tab-pane scripts-pane"><div class="scripts-layout">
    <aside class="card scripts-list-pane"><div class="spread"><h3>Scripts</h3><button class="btn small primary" id="script-new">+ New</button></div>
      <button class="btn small wide-btn" id="script-upload">Upload .py</button><input type="file" id="script-file" accept=".py,text/x-python" hidden>
      <div id="script-list" class="script-list">Loading…</div></aside>
    <section class="script-editor-pane">
      <div class="card"><div class="form-grid two"><label>Name<input id="script-name" placeholder="script.py" spellcheck="false"></label><label>Arguments<input id="script-args" placeholder="--size 512"></label></div>
        <textarea id="script-code" class="code-editor script-code" spellcheck="false" placeholder="# Python code..."></textarea>
        <div class="spread"><span class="muted tiny" id="script-hint">Scripts are saved in the library and copied to work/scripts/ when run.</span><div class="btn-row"><button class="btn" id="script-save">Save</button><button class="btn primary" id="script-run">Run</button><button class="btn danger hidden" id="script-stop">Stop</button></div></div>
      </div>
      <div class="card"><div class="spread"><b>Output</b><span class="chip" id="script-exit">Not run</span></div><pre class="job-output" id="script-output">Run the script to see live output here.</pre></div>
    </section></div></div>`
  const q = sel => root.querySelector(sel)
  const nameEl = q('#script-name'), argsEl = q('#script-args'), codeEl = q('#script-code'), outputEl = q('#script-output'), exitEl = q('#script-exit'), stopEl = q('#script-stop'), runEl = q('#script-run')

  function setExit(code, running = false) {
    if (running) { exitEl.textContent = 'Running…'; exitEl.className = 'chip warn-chip'; return }
    if (code === null || code === undefined) { exitEl.textContent = 'Not run'; exitEl.className = 'chip'; return }
    exitEl.textContent = code === 0 ? 'Exit 0' : `Exit ${code}`
    exitEl.className = `chip ${code === 0 ? 'ok-chip' : 'bad-chip'}`
  }
  function setHint(text) { q('#script-hint').textContent = text }
  function lastKey(id) { return `orbit.lastRun.${id}` }

  function renderList() {
    const box = q('#script-list')
    box.innerHTML = scripts.length ? scripts.map(s => `<div class="script-item ${s.id === selectedId ? 'active' : ''}" data-id="${esc(s.id)}"><button class="script-pick" data-pick="${esc(s.id)}" title="Double-click to rename">${esc(s.name)}</button><button class="icon script-del" data-del="${esc(s.id)}" title="Delete script" aria-label="Delete script">✕</button></div>`).join('') : '<span class="muted tiny">No scripts yet. Press + New.</span>'
    box.querySelectorAll('[data-pick]').forEach(b => {
      b.onclick = () => selectScript(b.dataset.pick)
      b.ondblclick = () => renameScript(b.dataset.pick)
    })
    box.querySelectorAll('[data-del]').forEach(b => b.onclick = e => { e.stopPropagation(); deleteScript(b.dataset.del) })
  }

  function selected() { return scripts.find(s => s.id === selectedId) || null }

  function selectScript(id) {
    if (job) { toast('A script is running. Wait for it to finish or stop it first.'); renderList(); return }
    const s = scripts.find(x => x.id === id); if (!s) return
    selectedId = id; localStorage.setItem(`orbit.script.${m.id}`, id)
    nameEl.value = s.name; codeEl.value = s.code || ''; argsEl.value = ''; dirty = false
    const last = JSON.parse(localStorage.getItem(lastKey(id)) || 'null')
    if (last && last.machine_id === m.id) { outputEl.textContent = last.output || '(no output)'; argsEl.value = last.args || ''; setExit(last.exit_code) }
    else { outputEl.textContent = 'Run the script to see live output here.'; setExit(null) }
    setHint('Saved in the library. It is copied to work/scripts/ when you press Run.')
    renderList(); nameEl.disabled = codeEl.disabled = false; runEl.disabled = false; q('#script-save').disabled = false
  }

  function clearEditor() {
    selectedId = null; nameEl.value = ''; codeEl.value = ''; argsEl.value = ''; outputEl.textContent = 'No script selected.'; setExit(null)
    nameEl.disabled = codeEl.disabled = true; runEl.disabled = q('#script-save').disabled = true
  }

  async function loadScripts(preferId = null) {
    try { scripts = await api('/api/scripts') } catch (e) { q('#script-list').innerHTML = `<span class="bad-text">${esc(e.message)}</span>`; return }
    const saved = preferId || localStorage.getItem(`orbit.script.${m.id}`)
    const pick = scripts.find(s => s.id === saved) || scripts[0]
    if (pick) { selectedId = null; selectScript(pick.id) } else { selectedId = null; renderList(); clearEditor() }
  }

  async function saveCurrent(silent = false) {
    const name = nameEl.value.trim(), code = codeEl.value
    if (!selectedId && !name) throw new Error('Enter a script name.')
    if (!name) throw new Error('Enter a script name.')
    const res = await api('/api/scripts', { id: selectedId || undefined, name, code })
    const idx = scripts.findIndex(s => s.id === res.id)
    if (idx >= 0) scripts[idx] = res; else scripts.push(res)
    scripts.sort((a, b) => a.name.localeCompare(b.name))
    selectedId = res.id; localStorage.setItem(`orbit.script.${m.id}`, res.id); dirty = false
    renderList(); setHint(`Saved at ${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`)
    if (!silent) toast('Script saved')
    return res
  }

  function setRunning(running) {
    q('#script-save').disabled = running; nameEl.disabled = running; runEl.disabled = running; stopEl.classList.toggle('hidden', !running)
    root.querySelectorAll('.script-pick, .script-del').forEach(b => b.disabled = running)
  }

  async function runScript() {
    if (job) return
    try {
      await saveCurrent(true)
      const res = await api(`/api/scripts/${selectedId}/run`, { machine_id: m.id, args: argsEl.value })
      job = { id: res.job_id, name: nameEl.value.trim(), args: argsEl.value, output: '' }
      outputEl.textContent = ''; setExit(null, true); setRunning(true)
      const current = job
      const follow = followJob(m.id, res.job_id, u => {
        if (!job || job.id !== res.job_id) return
        if (u.fresh?.length) { current.output += u.fresh.join('\n') + '\n'; outputEl.textContent = current.output; outputEl.scrollTop = outputEl.scrollHeight }
        if (!u.running && u.exit_code !== undefined && u.exit_code !== null) setExit(u.exit_code)
      })
      current.stopFollow = follow.stop
      const finished = await follow.promise
      if (dead) return
      const code = finished ? finished.exit_code : -1
      job = null; setRunning(false); setExit(code)
      if (finished) {
        localStorage.setItem(lastKey(selectedId), JSON.stringify({ machine_id: m.id, exit_code: code, output: current.output, args: current.args, at: Date.now() }))
        toast(code === 0 ? 'Script finished' : `Script exited with code ${code}`, code === 0 ? '' : 'bad')
        notifyDesktop('Orbit script finished', `${current.name}: exit code ${code}`)
      }
    } catch (e) { job = null; setRunning(false); toast(e.message, 'bad') }
  }

  q('#script-run').onclick = runScript
  q('#script-save').onclick = () => saveCurrent().catch(e => toast(e.message, 'bad'))
  q('#script-stop').onclick = async () => {
    if (!job) return
    stopEl.disabled = true
    try { await api(`/api/machines/${m.id}/jobs/${job.id}/stop`, {}); toast('Stopping script…') } catch (e) { toast(e.message, 'bad') }
    stopEl.disabled = false
  }
  codeEl.addEventListener('input', () => { dirty = true; setHint('Unsaved changes. Press Save or Run.') })
  nameEl.addEventListener('input', () => { dirty = true; setHint('Unsaved changes. Press Save or Run.') })
  codeEl.addEventListener('keydown', e => {
    if (e.key === 'Tab') { e.preventDefault(); const s = codeEl.selectionStart, en = codeEl.selectionEnd; codeEl.setRangeText('    ', s, en, 'end'); dirty = true; setHint('Unsaved changes. Press Save or Run.') }
  })

  function openNewModal(prefill = null) {
    modal(prefill ? 'Upload Python script' : 'New script', `<label>File name<input name="name" required value="${esc(prefill?.name || 'new-script.py')}" spellcheck="false"></label>${prefill ? `<p class="muted tiny">${esc(prefill.name)} · ${fmt(prefill.size)} · content is read from the chosen file.</p>` : '<p class="muted tiny">A .py script saved in the Scripts library. Run it on any machine.</p>'}`, async fd => {
      const name = String(fd.get('name') || '').trim(); if (!name) throw new Error('Enter a file name.')
      const code = prefill ? prefill.code : '# New Orbit script\nprint("Hello from Orbit")\n'
      const res = await api('/api/scripts', { name, code })
      scripts.push(res); selectedId = null; await loadScripts(res.id); toast(prefill ? 'Script uploaded' : 'Script created')
    }, { saveText: prefill ? 'Upload' : 'Create' })
  }
  q('#script-new').onclick = () => { if (job) { toast('Wait for the running script to finish.'); return } openNewModal() }
  q('#script-upload').onclick = () => { if (job) { toast('Wait for the running script to finish.'); return } q('#script-file').click() }
  q('#script-file').onchange = async e => {
    const file = e.target.files?.[0]; e.target.value = ''
    if (!file) return
    if (file.size > 2 * 1024 * 1024) { toast('That .py file is too large for the editor.', 'bad'); return }
    let text = ''
    try { text = await file.text() } catch (err) { toast('Could not read that file.', 'bad'); return }
    openNewModal({ name: file.name, size: file.size, code: text })
  }

  async function renameScript(id) {
    if (job) return
    const s = scripts.find(x => x.id === id); if (!s) return
    modal('Rename script', `<label>File name<input name="name" required value="${esc(s.name)}" spellcheck="false"></label>`, async fd => {
      const name = String(fd.get('name') || '').trim(); if (!name) throw new Error('Enter a file name.')
      const code = id === selectedId ? codeEl.value : s.code
      const res = await api('/api/scripts', { id: s.id, name, code })
      scripts[scripts.findIndex(x => x.id === id)] = res; scripts.sort((a, b) => a.name.localeCompare(b.name)); dirty = false
      await loadScripts(res.id); toast('Script renamed')
    }, { saveText: 'Rename' })
  }

  async function deleteScript(id) {
    if (job) { toast('Wait for the running script to finish or stop it first.'); return }
    const s = scripts.find(x => x.id === id); if (!s) return
    if (!await ask('Delete script', `Delete “${esc(s.name)}” from the Scripts library? Copies already on machines are not touched.`, 'Delete')) return
    try {
      await api(`/api/scripts/${id}`, undefined, 'DELETE'); localStorage.removeItem(lastKey(id))
      scripts = scripts.filter(x => x.id !== id); if (selectedId === id) selectedId = null
      if (scripts.length) selectScript(scripts[0].id); else { renderList(); clearEditor() }
      toast('Script deleted'); refreshState()
    } catch (e) { toast(e.message, 'bad') }
  }

  on(window, 'orbit:new-script', () => { if (!job) openNewModal() })
  loadScripts()
  return () => { dead = true; if (job?.stopFollow) job.stopFollow() }
}

// ------------------------------------------------------------------ Monitor
export function mountMonitor({ m, root, on }) {
  let mounted = true, timer = null, pipFollow = null
  const hist = { gpu: [], vram: [], temp: [], cpu: [] }
  root.innerHTML = `<div class="tab-pane monitor-pane">
    <div class="grid four">
      <div class="card spark-card"><div class="stat-label">GPU utilisation</div><div class="stat-value gpu-text" id="mon-gpu">—</div><canvas id="mon-gpu-c" class="mon-spark"></canvas><div class="muted tiny" id="mon-gpu-sub"></div></div>
      <div class="card spark-card"><div class="stat-label">GPU memory</div><div class="stat-value" id="mon-vram">—</div><canvas id="mon-vram-c" class="mon-spark"></canvas><div class="muted tiny" id="mon-vram-sub"></div></div>
      <div class="card spark-card"><div class="stat-label">GPU temperature</div><div class="stat-value warn-text" id="mon-temp">—</div><canvas id="mon-temp-c" class="mon-spark"></canvas><div class="muted tiny" id="mon-temp-sub"></div></div>
      <div class="card spark-card"><div class="stat-label">CPU</div><div class="stat-value ok-text" id="mon-cpu">—</div><canvas id="mon-cpu-c" class="mon-spark"></canvas><div class="muted tiny" id="mon-cpu-sub"></div></div>
    </div>
    <div class="card"><div class="grid two">
      <div><div class="spread"><span>RAM</span><span class="mono tiny muted" id="mon-ram-text">—</span></div><div class="bar big"><span class="bar-fill ok-fill" id="mon-ram-bar" style="width:0%"></span></div></div>
      <div><div class="spread"><span>Disk</span><span class="mono tiny muted" id="mon-disk-text">—</span></div><div class="bar big"><span class="bar-fill" id="mon-disk-bar" style="width:0%"></span></div></div>
    </div><div class="muted tiny" id="mon-status"></div></div>
    <div class="card"><div class="spread"><h3>Processes</h3><span class="muted tiny">Top 15 by CPU, refreshed every 2 seconds</span></div>
      <div class="table-scroll"><table><thead><tr><th>PID</th><th>User</th><th>CPU %</th><th>RAM</th><th>Name</th><th>Command</th><th></th></tr></thead><tbody id="mon-procs"><tr><td colspan="7" class="muted">Loading…</td></tr></tbody></table></div></div>
    <div class="card"><div class="spread"><h3>Install Python packages</h3></div><form id="mon-pip-form" class="pip-row"><input id="mon-pkg" placeholder="pip install … (for example: numpy pandas)" autocomplete="off"><button class="btn primary" type="submit">Install</button><button class="btn danger hidden" id="mon-pip-stop" type="button">Stop</button><span class="chip" id="mon-pip-state">Idle</span></form><pre class="job-output" id="mon-pip-log">pip output appears here.</pre></div>
  </div>`
  const q = sel => root.querySelector(sel)

  function drawSparks() {
    spark(q('#mon-gpu-c'), hist.gpu, '#a371f7'); spark(q('#mon-vram-c'), hist.vram, '#58a6ff'); spark(q('#mon-temp-c'), hist.temp, '#f5a524'); spark(q('#mon-cpu-c'), hist.cpu, '#3fd68c')
  }

  function renderSys(sys) {
    const gpu = sys.gpu?.[0]
    const setSpark = (key, value) => { hist[key].push(value); if (hist[key].length > 48) hist[key].shift() }
    if (gpu) {
      setSpark('gpu', Number(gpu.util_percent) || 0); setSpark('vram', gpu.mem_total_mb ? gpu.mem_used_mb / gpu.mem_total_mb * 100 : 0); setSpark('temp', Number(gpu.temp_c) || 0)
      q('#mon-gpu').textContent = `${Math.round(gpu.util_percent || 0)}%`; q('#mon-gpu-sub').textContent = gpu.name || ''
      q('#mon-vram').textContent = `${(gpu.mem_used_mb / 1024).toFixed(1)} GB`; q('#mon-vram-sub').textContent = `of ${(gpu.mem_total_mb / 1024).toFixed(1)} GB (${Math.round(gpu.mem_total_mb ? gpu.mem_used_mb / gpu.mem_total_mb * 100 : 0)}%)`
      q('#mon-temp').textContent = `${Math.round(gpu.temp_c || 0)}°C`; q('#mon-temp-sub').textContent = `${Math.round(gpu.power_w || 0)} W draw`
    } else {
      hist.gpu.push(0); hist.vram.push(0); hist.temp.push(0)
      q('#mon-gpu').textContent = m.provider === 'demo' ? 'No GPU' : 'No GPU'; q('#mon-gpu-sub').textContent = m.provider === 'demo' ? 'Demo machine runs on your laptop' : 'No NVIDIA GPU visible'
      q('#mon-vram').textContent = '—'; q('#mon-vram-sub').textContent = ''; q('#mon-temp').textContent = '—'; q('#mon-temp-sub').textContent = ''
    }
    setSpark('cpu', Number(sys.cpu_percent) || 0)
    q('#mon-cpu').textContent = `${Math.round(sys.cpu_percent || 0)}%`; q('#mon-cpu-sub').textContent = `${sys.cores} cores`
    const ramPct = sys.ram_total_mb ? sys.ram_used_mb / sys.ram_total_mb * 100 : 0
    const diskPct = sys.disk_total_gb ? sys.disk_used_gb / sys.disk_total_gb * 100 : 0
    q('#mon-ram-text').textContent = `${(sys.ram_used_mb / 1024).toFixed(1)} / ${(sys.ram_total_mb / 1024).toFixed(1)} GB (${Math.round(ramPct)}%)`
    q('#mon-ram-bar').style.width = `${Math.min(100, ramPct)}%`
    q('#mon-disk-text').textContent = `${Number(sys.disk_used_gb).toFixed(1)} / ${Number(sys.disk_total_gb).toFixed(1)} GB (${Math.round(diskPct)}%)`
    q('#mon-disk-bar').style.width = `${Math.min(100, diskPct)}%`
    q('#mon-status').textContent = ''
    drawSparks()
  }

  function renderProcs(procs) {
    q('#mon-procs').innerHTML = procs.length ? procs.map(p => `<tr><td class="mono">${esc(p.pid)}</td><td>${esc(p.user)}</td><td class="mono">${Number(p.cpu || 0).toFixed(1)}</td><td class="mono">${fmt((p.mem_mb || 0) * 1048576)}</td><td>${esc(p.name)}</td><td class="cmd-cell mono muted" title="${esc(p.cmd || '')}">${esc(p.cmd || '')}</td><td><button class="btn small danger" data-kill="${esc(p.pid)}" data-pname="${esc(p.name)}">Kill</button></td></tr>`).join('') : '<tr><td colspan="7" class="muted">No processes reported.</td></tr>'
    q('#mon-procs').querySelectorAll('[data-kill]').forEach(b => b.onclick = async () => {
      const pid = Number(b.dataset.kill)
      if (!await ask('Kill process', `Stop process ${pid} (${esc(b.dataset.pname || '')})? Any unsaved work in it may be lost.`, 'Kill')) return
      try { await api(`/api/machines/${m.id}/kill`, { pid }); toast(`Stopped process ${pid}`); refresh() } catch (e) { toast(e.message, 'bad') }
    })
  }

  async function refresh() {
    if (!mounted || document.visibilityState !== 'visible') return
    const [sysRes, procRes] = await Promise.allSettled([api(`/api/machines/${m.id}/sys`), api(`/api/machines/${m.id}/procs`)])
    if (!mounted) return
    if (sysRes.status === 'fulfilled') renderSys(sysRes.value)
    else q('#mon-status').textContent = m.provider === 'demo' ? 'Waiting for the machine…' : `Waiting for the machine… (${sysRes.reason?.message || 'not connected'})`
    if (procRes.status === 'fulfilled') renderProcs(procRes.value || [])
    else if (sysRes.status !== 'fulfilled') q('#mon-procs').innerHTML = '<tr><td colspan="7" class="muted">Process list is unavailable.</td></tr>'
  }

  q('#mon-pip-form').onsubmit = async e => {
    e.preventDefault()
    if (pipFollow) { toast('A pip job is already running.'); return }
    let raw = q('#mon-pkg').value.trim().replace(/^pip3?\s+install\s+/i, '').trim()
    const packages = raw.split(/\s+/).filter(Boolean)
    if (!packages.length) { toast('Enter package names, for example numpy pandas.', 'bad'); return }
    const logEl = q('#mon-pip-log'), chip = q('#mon-pip-state'), stop = q('#mon-pip-stop')
    logEl.textContent = ''; chip.textContent = 'Starting…'; chip.className = 'chip warn-chip'; stop.classList.remove('hidden')
    try {
      const res = await api(`/api/machines/${m.id}/pip`, { packages })
      pipFollow = { id: res.job_id }
      const follow = followJob(m.id, res.job_id, u => {
        if (u.fresh?.length) { logEl.textContent += u.fresh.join('\n') + '\n'; logEl.scrollTop = logEl.scrollHeight }
        if (u.running) chip.textContent = 'Installing…'
      })
      pipFollow.stopFollow = follow.stop
      const finished = await follow.promise
      pipFollow = null; stop.classList.add('hidden'); stop.disabled = false
      if (finished) {
        chip.textContent = finished.exit_code === 0 ? 'Done' : `Failed (exit ${finished.exit_code})`; chip.className = `chip ${finished.exit_code === 0 ? 'ok-chip' : 'bad-chip'}`
        toast(finished.exit_code === 0 ? 'pip install finished' : `pip exited with code ${finished.exit_code}`, finished.exit_code === 0 ? '' : 'bad')
        notifyDesktop('Orbit pip job finished', `pip install exited with code ${finished.exit_code}`)
      }
    } catch (err) { pipFollow = null; stop.classList.add('hidden'); chip.textContent = 'Failed'; chip.className = 'chip bad-chip'; logEl.textContent = err.message; toast(err.message, 'bad') }
  }
  q('#mon-pip-stop').onclick = async () => {
    if (!pipFollow) return
    q('#mon-pip-stop').disabled = true
    try { await api(`/api/machines/${m.id}/jobs/${pipFollow.id}/stop`, {}) } catch (e) { toast(e.message, 'bad') }
  }
  on(window, 'resize', () => drawSparks())
  refresh()
  timer = setInterval(refresh, 2000)
  return () => { mounted = false; clearInterval(timer); if (pipFollow?.stopFollow) pipFollow.stopFollow() }
}
