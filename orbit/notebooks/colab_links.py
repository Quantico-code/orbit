"""Saved Colab links. Orbit never starts or controls Colab notebooks."""
import time
import uuid
from urllib.parse import urlparse
from fastapi import APIRouter, HTTPException
from orbit import browser, db

router = APIRouter(prefix='/api/notebooks')
PREFIX = 'https://colab.research.google.com/'


def valid_url(url):
    if not isinstance(url, str) or not url.startswith(PREFIX):
        raise HTTPException(400, 'Enter a Colab link that starts with https://colab.research.google.com/')
    parsed = urlparse(url)
    if parsed.scheme != 'https' or parsed.hostname != 'colab.research.google.com' or parsed.username:
        raise HTTPException(400, 'Enter a Colab link that starts with https://colab.research.google.com/')
    return url


@router.get('/colab')
async def links():
    return await db.all('SELECT * FROM colab_links ORDER BY created_at DESC')


@router.post('/colab')
async def add(body: dict):
    title = str(body.get('title') or '').strip()
    if not title:
        raise HTTPException(400, 'Enter a title.')
    url = valid_url(body.get('url'))
    row = {'id': uuid.uuid4().hex, 'title': title[:120], 'url': url, 'created_at': time.time()}
    await db.execute('INSERT INTO colab_links(id,title,url,created_at) VALUES(?,?,?,?)', *row.values())
    return row


@router.delete('/colab/{lid}')
async def delete(lid: str):
    await db.execute('DELETE FROM colab_links WHERE id=?', lid)
    return {'ok': True}


@router.post('/colab/{lid}/open')
async def launch(lid: str):
    row = await db.one('SELECT url FROM colab_links WHERE id=?', lid)
    if not row:
        raise HTTPException(404, 'No such link.')
    try:
        url = valid_url(row['url'])
        browser.open_external(url, hosts={'colab.research.google.com'})
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(400, 'Only Colab links can be opened here.') from None
    return {'ok': True}
