"""Open whitelisted links in the normal default browser."""
import subprocess
from urllib.parse import urlparse

ALLOWED_HOSTS = {'www.kaggle.com', 'kaggle.com', 'colab.research.google.com'}


def check_url(url, hosts=ALLOWED_HOSTS):
    if not isinstance(url, str) or len(url) > 2048:
        raise ValueError('That link is not allowed.')
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('That link is not allowed.')
    if parsed.port not in (None, 80, 443):
        raise ValueError('That link is not allowed.')
    if parsed.hostname.lower() not in hosts:
        raise ValueError('Orbit only opens Kaggle and Colab links in your browser.')
    return url


def open_external(url, hosts=ALLOWED_HOSTS):
    url = check_url(url, hosts)
    subprocess.Popen(['open', url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True
