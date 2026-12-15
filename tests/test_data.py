"""Data library, hashing, manifest diff, input sync and attach/detach."""
import asyncio
import hashlib
import shutil
from pathlib import Path
import pytest
from fastapi import HTTPException


def test_add_file_and_folder_hashes_and_duplicates(db_ready, tmp_path):
    from orbit import library, config, db
    src = tmp_path / 'model.bin'
    src.write_bytes(b'model-bytes')
    folder = tmp_path / 'dataset'
    (folder / 'sub').mkdir(parents=True)
    (folder / 'a.txt').write_text('hello')
    (folder / 'sub' / 'b.txt').write_text('world')

    async def go():
        item = await library.add(src, 'My Model', 'first')
        assert item['kind'] == 'file' and item['size_bytes'] == 11
        assert item['sha256'] == hashlib.sha256(b'model-bytes').hexdigest()
        copied = Path(item['path']) / 'model.bin'
        assert copied.read_bytes() == b'model-bytes'
        assert Path(item['path']).is_relative_to(config.LIBRARY)
        with pytest.raises(HTTPException) as exc:
            await library.save if False else await library.add(src, 'My Model')
        assert exc.value.status_code == 409
        fitem = await library.add(folder, 'Dataset')
        assert fitem['kind'] == 'folder' and fitem['size_bytes'] == 10
        root = Path(fitem['path'])
        assert (root / 'sub' / 'b.txt').read_text() == 'world'
        listing = await library.listing()
        assert listing['total'] == 21 and len(listing['items']) == 2
        assert listing['free'] > 0
        # Name rejection
        with pytest.raises(HTTPException):
            await library.add(src, '   ')
        with pytest.raises(HTTPException):
            await library.add(src, 'bad/name')
        # Rename and description; attached Inputs folder names follow the new name.
        await db.execute('INSERT INTO machine_data(machine_id,data_id,dest) VALUES(?,?,?)', 'machine-rename', item['id'], library.dest('My Model'))
        await library.rename(item['id'], {'name': 'Renamed Model', 'description': 'new'})
        assert (await db.one('SELECT name,description FROM data_items WHERE id=?', item['id']))['name'] == 'Renamed Model'
        link = await db.one('SELECT dest FROM machine_data WHERE machine_id=? AND data_id=?', 'machine-rename', item['id'])
        assert link['dest'] == 'Renamed_Model'
        with pytest.raises(HTTPException) as exc:
            await library.rename(fitem['id'], {'name': 'Renamed Model'})
        assert exc.value.status_code == 409
    asyncio.run(go())


def test_manifest_diff_upload_order_and_cleanup(db_ready, tmp_path):
    from orbit import library
    src = tmp_path / 'data'
    src.mkdir()
    (src / 'one.txt').write_text('one')
    (src / 'sub').mkdir()
    (src / 'sub' / 'two.txt').write_text('two-two')

    class FakeClient:
        def __init__(self):
            self.calls = []
            self.remote = {}
        async def inputs_manifest(self):
            self.calls.append(('manifest',))
            return {'items': self.remote}
        async def inputs_folder(self, dest):
            self.calls.append(('folder', dest))
            self.remote.setdefault(dest, {})
        async def inputs_upload_file(self, dest, rel, path):
            data = Path(path).read_bytes()
            self.calls.append(('upload', dest, rel))
            self.remote.setdefault(dest, {})[rel] = hashlib.sha256(data).hexdigest()
            return {'ok': True, 'sha256': self.remote[dest][rel]}
        async def inputs_cleanup(self, keep):
            self.calls.append(('cleanup', keep))

    async def go():
        item = await library.add(src, 'Data')
        mid = 'machine-1'
        await library.db.execute('INSERT INTO machine_data(machine_id,data_id,dest) VALUES(?,?,?)', mid, item['id'], 'Data')
        await library.db.execute("INSERT INTO machines(id,name,provider,status,meta,created_at) VALUES(?,?,?,?,?,?)", mid, 'M', 'ssh', 'ready', '{}', 0)
        fake = FakeClient()
        progress = []
        async def report(text):
            progress.append(text)
        await library.sync_inputs({'id': mid}, fake, report)
        names = [c[0] for c in fake.calls]
        assert names == ['manifest', 'folder', 'upload', 'upload', 'cleanup']
        assert [c[2] for c in fake.calls if c[0] == 'upload'] == ['one.txt', 'sub/two.txt']
        assert fake.calls[-1] == ('cleanup', {'Data': ['one.txt', 'sub/two.txt']})
        assert any('Copying data' in p and 'MB' in p for p in progress)
        # Second sync copies nothing.
        fake.calls.clear()
        await library.sync_inputs({'id': mid}, fake, report)
        assert [c[0] for c in fake.calls] == ['manifest', 'cleanup']
        # Change one file in the library: only that file uploads.
        libfile = Path(item['path']) / 'one.txt'
        libfile.write_text('one-changed')
        fake.calls.clear()
        await library.sync_inputs({'id': mid}, fake, report)
        assert [c[2] for c in fake.calls if c[0] == 'upload'] == ['one.txt']
        # Detach: cleanup keep-list is empty and unwanted folder is removed.
        await library.db.execute('DELETE FROM machine_data WHERE machine_id=?', mid)
        fake.calls.clear()
        await library.sync_inputs({'id': mid}, fake, report)
        assert ('cleanup', {}) in fake.calls
    asyncio.run(go())


def test_attach_detach_triggers_sync_for_running_machines(db_ready, tmp_path, monkeypatch):
    from orbit import library, machines
    src = tmp_path / 'x.txt'
    src.write_text('x')
    calls = []

    async def fake_push(mid):
        calls.append(mid)
        return {'ok': True}

    async def go():
        item = await library.add(src, 'X')
        for mid, status in (('run1', 'ready'), ('run2', 'busy'), ('stopped', 'stopped')):
            await library.db.execute("INSERT INTO machines(id,name,provider,status,meta,created_at) VALUES(?,?,?,?,?,?)", mid, mid, 'ssh', status, '{}', 0)
        monkeypatch.setattr(machines, 'push_data', fake_push)
        result = await library.attach(item['id'], {'machine_ids': ['run1', 'run2', 'stopped']})
        assert result == {'ok': True}
        assert set(calls) == {'run1', 'run2'}
        assert 'stopped' not in calls
        calls.clear()
        await library.detach(item['id'], 'run1')
        assert calls == ['run1']
        rows = await library.db.all('SELECT * FROM machine_data WHERE machine_id=?', 'run1')
        assert rows == []
    asyncio.run(go())


def test_save_to_library_and_delete_removes_library_copy_only(db_ready, tmp_path):
    from orbit import library, config
    async def go():
        item = await library.add_bytes(b'from machine', 'result.txt', 'Result')
        assert Path(item['path'], 'result.txt').read_bytes() == b'from machine'
        other = await library.add_bytes(b'second', 'result.txt', 'Result 2')
        assert other['id'] != item['id']
        # A machine-side copy is external and must survive deleting the library item.
        machine_file = tmp_path / 'machine-work' / 'result.txt'
        machine_file.parent.mkdir()
        machine_file.write_bytes(b'from machine')
        await library.delete(item['id'])
        assert not (config.LIBRARY / item['id']).exists()
        assert machine_file.read_bytes() == b'from machine'
        assert await library.db.one('SELECT id FROM data_items WHERE id=?', item['id']) is None
    asyncio.run(go())
