"""Bộ đếm metrics tối giản, xuất theo định dạng Prometheus text."""
import threading
from collections import defaultdict

_lock = threading.Lock()
_counters: dict[tuple, float] = defaultdict(float)
_gauges: dict[tuple, float] = {}


def _key(name: str, labels: dict) -> tuple:
    return name, tuple(sorted(labels.items()))


def inc(name: str, value: float = 1, **labels):
    with _lock:
        _counters[_key(name, labels)] += value


def set_gauge(name: str, value: float, **labels):
    with _lock:
        _gauges[_key(name, labels)] = value


def snapshot() -> dict[str, float]:
    with _lock:
        items = list(_counters.items()) + list(_gauges.items())
    return {_fmt(name, labels): value for (name, labels), value in items}


def _fmt(name: str, labels: tuple) -> str:
    if not labels:
        return name
    return name + "{" + ",".join(f'{k}="{v}"' for k, v in labels) + "}"


def render() -> str:
    return "\n".join(f"feedmill_{k} {v}" for k, v in sorted(snapshot().items())) + "\n"
