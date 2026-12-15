"""Kaggle runs with a fake kaggle binary. No network and no real Kaggle calls."""
import asyncio
import json
import os
import re
import stat
import sys
from pathlib import Path
import pytest
from fastapi import HTTPException

from orbit import db, config, library
from orbit.notebooks import kaggle_runs

FAKE_KAGGLE = r'''#!{python}
import sys, os, json, pathlib
STATE = pathlib.Path({state!r})
args = sys.argv[1:]
with (STATE / 'calls.jsonl').open('a') as f:
    f.write(json.dumps(args) + '\n')
with (STATE / 'env.txt').open('a') as f:
    f.write(str(bool(os.environ.get('KAGGLE_USERNAME')) and bool(os.environ.get('KAGGLE_KEY'))) + '\n')
cmd = args[1] if len(args) > 1 else ''
if cmd == 'push':
    folder = pathlib.Path(args[args.index('-p') + 1])
    dest = STATE / 'pushed'
    dest.mkdir(exist_ok=True)
    for name in ('kernel-metadata.json', 'notebook.ipynb'):
        (dest / name).write_text((folder / name).read_text())
    print('Kernel pushed')
elif cmd == 'status':
    if {force_error!r}:
        print('Kernel status "error"')
        sys.exit(0)
    count = STATE / 'status_count'
    n = int(count.read_text()) if count.exists() else 0
    count.write_text(str(n + 1))
    st = ['queued', 'running', 'complete'][min(n, 2)]
    print('{{}} has status "{{}}"'.format(args[2], st))
elif cmd == 'output':
    folder = pathlib.Path(args[args.index('-p') + 1])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'result.txt').write_text('kaggle result\n')
    print('outputs downloaded')
'''


def fake_binary(tmp_path, name='fake_kaggle', force_error=False):
    state = tmp_path / ('fake-state-' + name)
    state.mkdir(exist_ok=True)
    script = tmp_path / name
    script.write_text(FAKE_KAGGLE.format(python=sys.executable, state=str(state), force_error=force_error))
    script.chmod(0o755)
    return script, state


def calls(state):
    path = state / 'calls.jsonl'
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_status_mapping_and_slug_rules():
    assert kaggle_runs.status('alice/k has status "queued"') == 'running'
    assert kaggle_runs.status('alice/k has status "running"') == 'running'
    assert kaggle_runs.status('alice/k has status "complete"') == 'complete'
    assert kaggle_runs.status('alice/k has status "error"') == 'error'
    assert kaggle_runs.status('cancelled by user') == 'error'
    with pytest.raises(ValueError):
        kaggle_runs.status('something unexpected')
    for title in ('Hello World', 'My Train! Run', '   ', 'A' * 100, 'UPPER_and-dots.v2'):
        ref = kaggle_runs.slug(title)
        assert re.fullmatch(r'orbit-[a-z0-9-]+-[a-f0-9]{5}', ref), (title, ref)
        assert ref.startswith('orbit-')


def test_kaggle_account_connect_file_permissions_and_disconnect(db_ready, tmp_path):
    kaggle_runs.credentials().unlink(missing_ok=True)
    source = tmp_path / 'kaggle.json'
    source.write_text(json.dumps({'username': 'alice', 'key': 'kg-secret-key-9999'}))
    res = asyncio.run(kaggle_runs.connect({'path': str(source)}))
    assert res == {'connected': True, 'username': 'alice', 'state': 'connected'}
    stored = kaggle_runs.credentials()
    assert stored == config.ROOT / 'kaggle' / 'kaggle.json'
    assert stored.stat().st_mode & 0o777 == 0o600
    assert 'kg-secret-key-9999' not in stored.read_text()  # encrypted at rest
    assert asyncio.run(kaggle_runs.account())['username'] == 'alice'
    # Invalid JSON / missing fields are rejected with a plain message.
    bad = tmp_path / 'bad.json'
    bad.write_text(json.dumps({'username': 'alice'}))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(kaggle_runs.connect({'path': str(bad)}))
    assert exc.value.status_code == 400 and 'kaggle.json' in exc.value.detail
    asyncio.run(kaggle_runs.disconnect())
    assert not stored.exists() and asyncio.run(kaggle_runs.account())['connected'] is False


def test_not_signed_in_errors(db_ready, monkeypatch):
    kaggle_runs.credentials().unlink(missing_ok=True)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(kaggle_runs.start({'title': 'Run', 'script_id': 'hello', 'accelerator': 'CPU'}))
    assert exc.value.status_code == 409 and exc.value.detail == 'Connect Kaggle in Settings'
    with pytest.raises(RuntimeError, match='Connect Kaggle in Settings'):
        kaggle_runs.cli('alice', 'status', 'alice/x')


def test_run_lifecycle_metadata_outputs_and_delete(db_ready, tmp_path, monkeypatch):
    fake, state = fake_binary(tmp_path)
    monkeypatch.setenv('ORBIT_KAGGLE_BIN', str(fake))
    async def no_sleep(delay):
        return None
    monkeypatch.setattr(kaggle_runs, '_sleep', no_sleep)
    monkeypatch.setattr(kaggle_runs, 'POLL_INTERVAL', 0)
    kaggle_runs.credentials().unlink(missing_ok=True)
    src = tmp_path / 'kaggle.json'
    src.write_text(json.dumps({'username': 'alice', 'key': 'kg-key-123456'}))
    asyncio.run(kaggle_runs.connect({'path': str(src)}))

    async def wait_done(rid):
        for _ in range(300):
            row = await db.one('SELECT * FROM kaggle_runs WHERE id=?', rid)
            if row['status'] in ('complete', 'error'):
                return row
            await asyncio.sleep(0.02)
        raise AssertionError('run did not finish')

    async def go():
        script = await db.one('SELECT * FROM scripts WHERE id=?', 'hello')
        assert script is not None
        run = await kaggle_runs.start({'title': 'My Train! Run', 'script_id': 'hello', 'accelerator': 'T4 ×2'})
        assert run['status'] == 'queued' and run['kernel_ref'].startswith('alice/orbit-my-train-run-')
        assert re.fullmatch(r'alice/orbit-my-train-run-[a-f0-9]{5}', run['kernel_ref'])
        row = await wait_done(run['id'])
        assert row['status'] == 'complete' and row['ended_at'] is not None
        assert 'Outputs downloaded' in row['message']
        # Saved metadata and notebook contents
        meta = json.loads((state / 'pushed' / 'kernel-metadata.json').read_text())
        assert meta == {'id': run['kernel_ref'], 'title': 'My Train! Run', 'code_file': 'notebook.ipynb', 'language': 'python',
                        'kernel_type': 'notebook', 'is_private': True, 'enable_gpu': True, 'enable_internet': True, 'dataset_sources': []}
        nb = json.loads((state / 'pushed' / 'notebook.ipynb').read_text())
        assert len(nb['cells']) == 2
        first = ''.join(nb['cells'][0]['source'])
        second = ''.join(nb['cells'][1]['source'])
        assert first.startswith('%%writefile /kaggle/working/run.py\n') and 'Hello from Orbit' in first and script['code'] in first
        assert second.strip() == '!python /kaggle/working/run.py'
        # CLI call order and flags: push -p, status polling, output -p <run folder>
        logged = calls(state)
        assert logged[0][:2] == ['kernels', 'push'] and logged[0][2] == '-p'
        assert all('--accelerator' not in a for a in logged)
        statuses = [a for a in logged if a[:2] == ['kernels', 'status']]
        assert len(statuses) == 3 and all(a[2] == run['kernel_ref'] for a in statuses)
        out_calls = [a for a in logged if a[:2] == ['kernels', 'output']]
        assert len(out_calls) == 1
        assert out_calls[0] == ['kernels', 'output', run['kernel_ref'], '-p', run['outputs_dir']]
        assert Path(run['outputs_dir']) == config.NOTEBOOKS / run['id']
        assert all(line.strip() == 'True' for line in (state / 'env.txt').read_text().splitlines())
        assert 'kg-key-123456' not in (state / 'calls.jsonl').read_text()
        # Output listing, download and save to library.
        outs = await kaggle_runs.outputs(run['id'])
        assert outs == [{'name': 'result.txt', 'size': len('kaggle result\n')}]
        dl = await kaggle_runs.download(run['id'], 'result.txt')
        assert Path(dl.path).read_text() == 'kaggle result\n'
        item = await kaggle_runs.save(run['id'], 'result.txt')
        assert Path(item['path'], 'result.txt').read_text() == 'kaggle result\n'
        with pytest.raises(HTTPException) as exc:
            await kaggle_runs.save(run['id'], 'result.txt')
        assert exc.value.status_code == 409
        with pytest.raises(HTTPException) as exc:
            await kaggle_runs.output(run['id'], '../outside.txt')
        assert exc.value.status_code == 404
        # Delete removes row and downloaded outputs.
        await kaggle_runs.remove(run['id'])
        assert await db.one('SELECT * FROM kaggle_runs WHERE id=?', run['id']) is None
        assert not Path(run['outputs_dir']).exists()
        # CPU accelerator has enable_gpu false.
        (state / 'status_count').unlink()
        cpu = await kaggle_runs.start({'title': 'CPU Job', 'script_id': 'hello', 'accelerator': 'CPU'})
        crow = await wait_done(cpu['id'])
        assert crow['status'] == 'complete'
        cmeta = json.loads((state / 'pushed' / 'kernel-metadata.json').read_text())
        assert cmeta['enable_gpu'] is False and cmeta['id'] == cpu['kernel_ref'] and cmeta['is_private'] is True
        await kaggle_runs.remove(cpu['id'])
    asyncio.run(go())
    asyncio.run(kaggle_runs.disconnect())


def test_failed_run_marks_error_and_downloads_nothing(db_ready, tmp_path, monkeypatch):
    fake, state = fake_binary(tmp_path, 'fake_error', force_error=True)
    monkeypatch.setenv('ORBIT_KAGGLE_BIN', str(fake))
    async def no_sleep(delay):
        return None
    monkeypatch.setattr(kaggle_runs, '_sleep', no_sleep)
    monkeypatch.setattr(kaggle_runs, 'POLL_INTERVAL', 0)
    src = tmp_path / 'kaggle.json'
    src.write_text(json.dumps({'username': 'alice', 'key': 'kg-key-123456'}))
    asyncio.run(kaggle_runs.connect({'path': str(src)}))

    async def go():
        run = await kaggle_runs.start({'title': 'Bad Job', 'script_id': 'hello', 'accelerator': 'P100'})
        for _ in range(200):
            row = await db.one('SELECT * FROM kaggle_runs WHERE id=?', run['id'])
            if row['status'] in ('complete', 'error'):
                break
            await asyncio.sleep(0.02)
        assert row['status'] == 'error' and row['ended_at'] is not None
        assert 'error' in row['message'].lower() or 'Kaggle' in row['message']
        assert not any(a[:2] == ['kernels', 'output'] for a in calls(state))
        await kaggle_runs.remove(run['id'])
    asyncio.run(go())
    asyncio.run(kaggle_runs.disconnect())
