"""API vận hành: health check (dùng cho deploy/rollback), metrics, status, thao tác DLQ."""
import threading

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse, PlainTextResponse

from . import broker, config, db, metrics

app = FastAPI(title="De Heus Integration Service – Ops API", version=config.APP_VERSION)

# worker.py đăng ký các thread nền vào đây để health check biết chúng còn sống
WORKERS: dict[str, threading.Thread] = {}


@app.get("/health")
def health():
    checks = {}
    try:
        db.ping()
        checks["database"] = "ok"
    except Exception as e:
        db.reset()
        checks["database"] = f"fail: {e}"
    try:
        broker.queue_depths()
        checks["rabbitmq"] = "ok"
    except Exception as e:
        checks["rabbitmq"] = f"fail: {e}"
    for name, t in WORKERS.items():
        checks[f"worker:{name}"] = "ok" if t.is_alive() else "dead"
    if config.FAIL_HEALTHCHECK:
        checks["release"] = "fail: simulated bad release"

    healthy = all(v == "ok" for v in checks.values())
    return JSONResponse(
        {"status": "ok" if healthy else "fail", "version": config.APP_VERSION, "checks": checks},
        status_code=200 if healthy else 503,
    )


@app.get("/metrics", response_class=PlainTextResponse)
def prometheus_metrics():
    try:
        for queue, depth in broker.queue_depths().items():
            metrics.set_gauge("queue_depth", depth, queue=queue)
    except Exception:
        pass
    return metrics.render()


@app.get("/status")
def status():
    try:
        depths = broker.queue_depths()
    except Exception as e:
        depths = {"error": str(e)}
    return {
        "version": config.APP_VERSION,
        "unit_aliases": config.UNIT_ALIASES,
        "data": db.summary(),
        "queues": depths,
        "counters": metrics.snapshot(),
        "recent_deviations": db.recent_deviations(5),
    }


@app.post("/admin/dlq/{queue}/replay")
def replay(queue: str, limit: int = Query(100, ge=1, le=10000)):
    try:
        moved = broker.replay_dlq(queue, limit)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return {"queue": queue, "replayed": moved}
