"""Start Orbit: a native window when pywebview works, else the default browser."""
import asyncio
import os
import socket
import sys
import threading
import time
import webbrowser

from . import __version__, config, db, machines, secrets_store
from .main import app

URL = f'http://{config.HOST}:{config.PORT}/'


def wait_for_port(timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            with socket.create_connection((config.HOST, config.PORT), timeout=0.4):
                return True
        except OSError:
            time.sleep(0.15)
    return False


def prepare():
    config.ensure()
    config.DB.parent.mkdir(parents=True, exist_ok=True)

    async def before():
        await db.init_db()
        await secrets_store.refresh_known()
        await machines.sync_stale()
    asyncio.run(before())


def main():
    prepare()
    if os.getenv('ORBIT_NO_BROWSER') == '1':
        import uvicorn
        print(f'Orbit {__version__} at {URL}', flush=True)
        uvicorn.run(app, host=config.HOST, port=config.PORT, log_level='warning', access_log=False)
        return
    webview = None
    if os.getenv('ORBIT_NO_WINDOW') != '1':
        try:
            import webview as _webview
            webview = _webview
        except Exception:
            webview = None
    if webview is not None:
        import uvicorn
        server = uvicorn.Server(uvicorn.Config(app, host=config.HOST, port=config.PORT, log_level='warning', access_log=False))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        if wait_for_port():
            try:
                webview.create_window('Orbit', URL, width=1280, height=820, min_size=(960, 640))
                webview.start()
                return
            except Exception:
                webbrowser.open(URL)
                thread.join()
                return
        print('Orbit could not start its local server.', file=sys.stderr)
        sys.exit(1)
    import uvicorn

    def open_later():
        if wait_for_port():
            webbrowser.open(URL)
    threading.Thread(target=open_later, daemon=True).start()
    print(f'Orbit {__version__} at {URL}', flush=True)
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level='warning', access_log=False)


if __name__ == '__main__':
    main()
