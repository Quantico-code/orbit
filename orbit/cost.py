"""Estimated RunPod cost. RunPod itself is the source of billing truth."""
import time

_now = time.time


def update(machine, now=None):
    """Accrue seconds while the pod exists. A pod may still bill in error/lost states until Stop or Delete."""
    if machine.get('provider') != 'runpod':
        return
    meta = machine.setdefault('meta', {})
    now = _now() if now is None else now
    since = meta.pop('cost_since', None)
    if since is not None:
        meta['cost_seconds'] = round(meta.get('cost_seconds', 0) + max(0.0, now - since), 3)
    if machine.get('status') != 'stopped':
        meta['cost_since'] = now


def describe(machine, now=None):
    meta = dict(machine.get('meta') or {}) if machine.get('provider') == 'runpod' else {}
    copy = {**machine, 'meta': meta}
    update(copy, now)
    seconds = int(meta.get('cost_seconds', 0))
    hourly = float(meta.get('pod_hourly') or 0)
    return {'seconds': seconds, 'hourly': hourly, 'total': round(seconds * hourly / 3600, 4), 'estimated': True}


def duration(seconds):
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes = rest // 60
    if hours:
        return f'{hours}h {minutes:02d}m'
    return f'{minutes}m {rest % 60:02d}s'


def line(machine):
    d = describe(machine)
    if machine.get('provider') != 'runpod':
        return ''
    return f"Runs about ${d['hourly']:.2f}/hr · {duration(d['seconds'])} · about ${d['total']:.2f} so far (estimated). Press Stop when you are done."
