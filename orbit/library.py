"""Data library on this laptop and input sync to agents."""
import asyncio
import contextlib
import hashlib
import json
import re
import shutil
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request
from starlette.datastructures import UploadFile
from . import config, db, events

router = APIRouter(prefix='/api/data')
_cache = {}


def dest(name):
    if not isinstance(name, str) or not name.strip(' .') or '/' in name or '\x00' in name:
        raise HTTPException(400, 'Choose a valid name.')
    return re.sub(r'[^A-Za-z0-9_.-]', '_', name)


def files(path):
    if path.is_file():
        return [path]
    return sorted(p for p in path.rglob('*') if p.is_file() and not p.is_symlink())


def digest(path):
    path = Path(path)
    stat = path.stat()
    stamp = stat.st_mtime_ns, stat.st_size
    cached = _cache.get(path)
    if not cached or cached[0] != stamp:
        h = hashlib.sha256()
        with path.open('rb') as f:
            for chunk in iter(lambda: f.read(1048576), b''):
                h.update(chunk)
        _cache[path] = (stamp, h.hexdigest())
    return _cache[path][1]


def copy(src, root):
    src = Path(src).expanduser()
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        if src.resolve() == root.resolve() or root.resolve().is_relative_to(src.resolve()):
            raise HTTPException(400, 'Choose a folder outside the Orbit library.')
        for p in files(src):
            target = root / p.relative_to(src)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, target)
        paths = files(root)
        h = hashlib.sha256()
        for p in paths:
            h.update(str(p.relative_to(root)).encode() + bytes.fromhex(digest(p)))
        return sum(p.stat().st_size for p in paths), h.hexdigest()
    if src.is_file():
        target = root / src.name
        shutil.copyfile(src, target)
        return target.stat().st_size, digest(target)
    raise HTTPException(400, 'File not found.')


async def add(path, name, description=''):
    dest(name)
    if not str(name).strip():
        raise HTTPException(400, 'Enter a name.')
    id = uuid.uuid4().hex
    src = Path(path).expanduser()
    root = config.LIBRARY / id
    try:
        size, sha = await asyncio.to_thread(copy, src, root)
        await db.execute('INSERT INTO data_items(id,name,kind,path,size_bytes,sha256,description,created_at) VALUES(?,?,?,?,?,?,?,?)',
                         id, name.strip(), 'folder' if src.is_dir() else 'file', str(root), size, sha, description or '', time.time())
    except sqlite3.IntegrityError:
        await asyncio.to_thread(shutil.rmtree, root, True)
        raise HTTPException(409, 'Name already in use.') from None
    except HTTPException:
        await asyncio.to_thread(shutil.rmtree, root, True)
        raise
    except Exception:
        await asyncio.to_thread(shutil.rmtree, root, True)
        raise
    return await db.one('SELECT * FROM data_items WHERE id=?', id)


async def add_bytes(data, filename, name, description=''):
    """Put bytes into the library as a new file item (used for Save to library)."""
    with tempfile.TemporaryDirectory() as tmp:
        safe_name = Path(filename or 'file.bin').name or 'file.bin'
        target = Path(tmp) / safe_name
        target.write_bytes(data)
        return await add(target, name or safe_name, description)


async def _ingest(files):
    tmp = tempfile.mkdtemp(prefix='orbit-ingest-')
    root = Path(tmp) / 'item'
    root.mkdir()
    try:
        for index, (filename, rel, content) in enumerate(files):
            rel = str(rel or filename or f'file-{index}')
            pure = Path(rel)
            if pure.is_absolute() or '..' in pure.parts or not pure.name:
                raise HTTPException(400, 'Invalid path.')
            target = root / pure
            target.parent.mkdir(parents=True, exist_ok=True)
            if hasattr(content, 'file'):
                with target.open('wb') as f:
                    await asyncio.to_thread(shutil.copyfileobj, content.file, f)
            else:
                target.write_bytes(content)
        is_folder = len(files) > 1 or any(('/' in str(rel) or str(rel) != str(fn)) for fn, rel, _ in files)
        return tmp, (root if is_folder else next(root.iterdir()))
    except Exception:
        shutil.rmtree(tmp, True)
        raise


@router.post('')
async def create(request: Request):
    content_type = request.headers.get('content-type', '')
    if 'multipart' not in content_type:
        body = await request.json()
        if not body.get('path'):
            raise HTTPException(400, 'Choose a file or folder.')
        return await add(body['path'], body.get('name') or Path(body['path']).name, body.get('description', ''))
    tmp = None
    try:
        async with request.form(max_files=50000, max_fields=50000) as form:
            uploads = form.getlist('file')
            if not uploads:
                raise HTTPException(400, 'Choose a file or folder.')
            paths = form.getlist('path')
            if not paths:
                paths = [getattr(f, 'filename', f'file-{i}') for i, f in enumerate(uploads)]
            while len(paths) < len(uploads):
                paths.append(getattr(uploads[len(paths)], 'filename', 'file'))
            entries = [(getattr(f, 'filename', ''), paths[i], f) for i, f in enumerate(uploads) if isinstance(f, UploadFile)]
            if not entries:
                raise HTTPException(400, 'Choose a file or folder.')
            tmp, src = await _ingest(entries)
            name = form.get('name') or (Path(entries[0][1]).parts[0] if entries[0][1] else entries[0][0])
            return await add(src, name, form.get('description', ''))
    finally:
        if tmp:
            shutil.rmtree(tmp, True)


@router.get('')
async def listing():
    config.LIBRARY.mkdir(parents=True, exist_ok=True)
    items = await db.all('SELECT * FROM data_items ORDER BY name')
    links = await db.all('SELECT * FROM machine_data')
    for item in items:
        item['machine_ids'] = [x['machine_id'] for x in links if x['data_id'] == item['id']]
        item['attachments'] = {x['machine_id']: x['dest'] for x in links if x['data_id'] == item['id']}
    return dict(items=items, total=sum(x['size_bytes'] for x in items), free=shutil.disk_usage(config.LIBRARY).free)


async def _upload_inputs(client, queue, total, progress):
    start, done = time.monotonic(), 0
    for d, rel, p in queue:
        with contextlib.suppress(Exception):
            await progress(f'Copying data {done / 1048576:.1f} MB / {total / 1048576:.1f} MB')
        await client.inputs_upload_file(d, rel, p)
        done += p.stat().st_size
        with contextlib.suppress(Exception):
            elapsed = max(0.05, time.monotonic() - start)
            await progress(f'Copying data {done / 1048576:.1f} MB / {total / 1048576:.1f} MB · {done / 1048576 / elapsed:.1f} MB/s')


async def sync_inputs(machine, client, progress=None):
    async def report(_text):
        if progress:
            await progress(_text)
    remote_doc = await client.inputs_manifest()
    remote = remote_doc.get('items', {})
    keep, queue = {}, []
    rows = await db.all('SELECT d.path,d.name,m.dest FROM machine_data m JOIN data_items d ON d.id=m.data_id WHERE m.machine_id=? ORDER BY d.name', machine['id'])
    for row in rows:
        d, root = row['dest'], Path(row['path'])
        if d in keep:
            raise RuntimeError('Two data items use the same input folder name.')
        if not root.exists():
            raise RuntimeError(f"Library copy of {row['name']} is missing.")
        keep[d] = {}
        if d not in remote:
            await client.inputs_folder(d)
        for p in await asyncio.to_thread(files, root):
            rel = p.relative_to(root).as_posix() if root.is_dir() else p.name
            keep[d][rel] = await asyncio.to_thread(digest, p)
            if remote.get(d, {}).get(rel) != keep[d][rel]:
                queue.append((d, rel, p))
    total = sum(p.stat().st_size for _, _, p in queue)
    await _upload_inputs(client, queue, total, report)
    await client.inputs_cleanup({d: list(rels) for d, rels in keep.items()})
    return dict(queued=len(queue), bytes=total)


async def refresh(ids):
    for mid in ids:
        row = await db.one('SELECT id, status FROM machines WHERE id=?', mid)
        if row and row.get('status') in ('ready', 'busy'):
            from . import machines
            await machines.push_data(mid)
    return {'ok': True}


@router.post('/{id}/attach')
async def attach(id: str, body: dict):
    row = await db.one('SELECT name FROM data_items WHERE id=?', id)
    if not row:
        raise HTTPException(404, 'Item not found.')
    ids = [str(x) for x in body.get('machine_ids', [])]
    d = dest(row['name'])
    for mid in ids:
        m = await db.one('SELECT id FROM machines WHERE id=?', mid)
        if not m:
            raise HTTPException(404, 'Machine not found.')
        if await db.one('SELECT * FROM machine_data WHERE machine_id=? AND dest=? AND data_id!=?', mid, d, id):
            raise HTTPException(409, 'Input folder name already in use on that machine.')
    for mid in ids:
        await db.execute('INSERT OR REPLACE INTO machine_data(machine_id,data_id,dest) VALUES(?,?,?)', mid, id, d)
    return await refresh(ids)


@router.delete('/{id}/attach/{mid}')
async def detach(id: str, mid: str):
    await db.execute('DELETE FROM machine_data WHERE data_id=? AND machine_id=?', id, mid)
    return await refresh([mid])


@router.patch('/{id}')
async def rename(id: str, body: dict):
    row = await db.one('SELECT * FROM data_items WHERE id=?', id)
    if not row:
        raise HTTPException(404, 'Item not found.')
    name = body.get('name', row['name'])
    new_dest = dest(name)
    desc = body.get('description', row['description'] or '')
    attached = await db.all('SELECT machine_id FROM machine_data WHERE data_id=?', id)
    for link in attached:
        conflict = await db.one('SELECT 1 FROM machine_data WHERE machine_id=? AND dest=? AND data_id!=?', link['machine_id'], new_dest, id)
        if conflict:
            raise HTTPException(409, 'Another data item on a machine already uses that input folder name.')
    try:
        await db.execute('UPDATE data_items SET name=?, description=? WHERE id=?', name, desc, id)
    except sqlite3.IntegrityError:
        raise HTTPException(409, 'Name already in use.') from None
    if attached:
        await db.execute('UPDATE machine_data SET dest=? WHERE data_id=?', new_dest, id)
        with contextlib.suppress(Exception):
            await refresh([link['machine_id'] for link in attached])
    return {'ok': True, 'name': name, 'description': desc}


@router.delete('/{id}')
async def delete(id: str):
    if not re.fullmatch(r'[a-f0-9]{32}', id):
        raise HTTPException(400, 'Invalid item.')
    await db.execute('DELETE FROM machine_data WHERE data_id=?', id)
    await db.execute('DELETE FROM data_items WHERE id=?', id)
    await asyncio.to_thread(shutil.rmtree, config.LIBRARY / id, True)
    for p in list(_cache):
        with contextlib.suppress(Exception):
            if config.LIBRARY / id in p.parents or p == config.LIBRARY / id:
                _cache.pop(p, None)
    return {'ok': True}
