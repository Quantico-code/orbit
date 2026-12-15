"""Encrypted secrets, scopes and masking. No keychain or network."""
import asyncio
import json
import pytest
from fastapi import HTTPException


def test_fernet_round_trip_with_temp_key(orbit_home, monkeypatch):
    from orbit import secrets_store, config
    other = orbit_home / 'second-root'
    other.mkdir()
    monkeypatch.setattr(config, 'ROOT', other)
    token = secrets_store.encrypt_text('hello world')
    assert token != 'hello world' and 'hello' not in token
    assert secrets_store.decrypt_text(token) == 'hello world'
    keyfile = other / 'secret.key'
    assert keyfile.exists()
    assert keyfile.stat().st_mode & 0o777 == 0o600
    # A second root has a distinct key and cannot decrypt the first token.
    third = orbit_home / 'third-root'
    third.mkdir()
    monkeypatch.setattr(config, 'ROOT', third)
    with pytest.raises(Exception):
        secrets_store.decrypt_text(token)


def test_key_validation_and_uppercase(db_ready):
    from orbit import secrets_store
    assert secrets_store.validate_key('openai_api_key') == 'OPENAI_API_KEY'

    async def go():
        saved = await secrets_store.save('my_key', 'hunter2xyz', {'all': True})
        assert saved['key'] == 'MY_KEY'
        assert await secrets_store.get('my_key') == 'hunter2xyz'
        with pytest.raises(HTTPException):
            await secrets_store.save('lower-case-is-fine-but-check', 'x', {'all': True})
        for bad in ('1ABC', 'A', 'BAD-KEY', '', 'A' * 70, 'abc def'):
            with pytest.raises(HTTPException):
                await secrets_store.save(bad, 'v', {'all': True})
        with pytest.raises(HTTPException):
            await secrets_store.save('GOOD_KEY', '', {'all': True})
        with pytest.raises(HTTPException):
            await secrets_store.save('GOOD_KEY', 'v', {'nothing': []})
        with pytest.raises(HTTPException):
            await secrets_store.save('GOOD_KEY', 'v', {'all': True, 'machine_ids': ['a']})
    asyncio.run(go())


def test_scope_matching_and_push_only_that_machine(db_ready):
    from orbit import secrets_store, machines
    asyncio.run(secrets_store.save('EVERY', 'all-value-1111', {'all': True}))
    asyncio.run(secrets_store.save('ONLY_A', 'a-value-2222', {'machine_ids': ['a']}))
    asyncio.run(secrets_store.save('ONLY_B', 'b-value-3333', {'machine_ids': ['b']}))
    asyncio.run(secrets_store.save('GROUP_G', 'g-value-4444', {'groups': ['gpu']}))

    async def go():
        env_a = await secrets_store.for_machine({'id': 'a', 'grp': 'cpu'})
        assert env_a == {'EVERY': 'all-value-1111', 'ONLY_A': 'a-value-2222'}
        env_b = await secrets_store.for_machine({'id': 'b', 'grp': 'gpu'})
        assert env_b == {'EVERY': 'all-value-1111', 'ONLY_B': 'b-value-3333', 'GROUP_G': 'g-value-4444'}
        assert 'ONLY_A' not in env_b and 'ONLY_B' not in env_a
        sent = []
        class FakeClient:
            async def push_secrets(self, env):
                sent.append(env)
                return {'count': len(env)}
        machine = {'id': 'a', 'grp': 'cpu'}
        ok, error = await machines._push_secrets(machine, FakeClient())
        assert ok and error is None
        assert sent == [{'EVERY': 'all-value-1111', 'ONLY_A': 'a-value-2222'}]
        assert 'ONLY_B' not in sent[0] and 'GROUP_G' not in sent[0]
    asyncio.run(go())


def test_list_masked_has_no_values_and_replaces_by_key(db_ready):
    from orbit import secrets_store
    async def go():
        first = await secrets_store.save('MY_TOKEN', 'hunter2xyz', {'all': True})
        rows = await secrets_store.list_masked()
        assert len(rows) == 1
        row = rows[0]
        assert row['key'] == 'MY_TOKEN'
        assert row['masked'] == '••••••••2xyz'
        text = json.dumps(rows)
        assert 'hunter2xyz' not in text
        assert 'value_enc' not in row
        # Short values never reveal themselves.
        await secrets_store.save('SHORT', 'abcd', {'all': True})
        short = next(r for r in await secrets_store.list_masked() if r['key'] == 'SHORT')
        assert short['masked'] == '••••••••'
        # Replacing an existing key updates the same row and keeps the new value masked.
        second = await secrets_store.save('my_token', 'new-secret-abcd9', {'machine_ids': ['m1']})
        assert second['id'] == first['id']
        rows = await secrets_store.list_masked()
        assert len(rows) == 2
        replaced = next(r for r in rows if r['key'] == 'MY_TOKEN')
        assert replaced['masked'].endswith('bcd9') and replaced['scope'] == {'machine_ids': ['m1']}
        assert 'new-secret-abcd9' not in json.dumps(rows)
        assert await secrets_store.get('MY_TOKEN') == 'new-secret-abcd9'
        # Unknown get returns None; delete removes it.
        assert await secrets_store.get('MISSING') is None
        await secrets_store.delete(first['id'])
        assert await secrets_store.get('MY_TOKEN') is None
    asyncio.run(go())


def test_mask_secret_text():
    from orbit import secrets_store
    assert secrets_store.mask_secret_text('key=abc123 and abc123', ['abc123']) == 'key=•••• and ••••'
    assert secrets_store.mask_secret_text('x short y', {'A': 'x'}) == 'x short y' or '••••' in secrets_store.mask_secret_text('x short y', {'A': 'x'})
    # Longer values are replaced first, so a short value inside a long one cannot leak part of it.
    assert secrets_store.mask_secret_text('token hunter2xyz', ['hunter', 'hunter2xyz']) == 'token ••••'
    assert 'secret' not in secrets_store.mask_secret_text('Error with secret-value here', ['secret-value'])
