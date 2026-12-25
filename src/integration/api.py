"""API vận hành: health check (liveness/readiness), metrics, status, thao tác DLQ."""
import secrets
import threading

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse, PlainTextResponse

from . import broker, config, db, metrics

app = FastAPI(title="Feed Mill Integration Service – Ops API", version=config.APP_VERSION)

# worker.py ghi vào đây: các thread nền (để health check biết chúng còn sống)
# và kết quả self-check lúc khởi động.
WORKERS: dict[str, threading.Thread] = {}
STARTUP_PROBLEMS: list[str] = []


def require_admin(x_admin_token: str | None = Header(None)):
    if not config.ADMIN_TOKEN:
        raise HTTPException(403, "Admin API đang tắt (chưa cấu hình ADMIN_TOKEN)")
    if not secrets.compare_digest((x_admin_token or "").encode(), config.ADMIN_TOKEN.encode()):
        raise HTTPException(401, "Sai hoặc thiếu header X-Admin-Token")


def _process_checks() -> dict[str, str]:
    """Trạng thái của chính process: self-check lúc khởi động + các thread nền."""
    checks = {"startup": ("fail: " + "; ".join(STARTUP_PROBLEMS)) if STARTUP_PROBLEMS else "ok"}
    for name, t in WORKERS.items():
        checks[f"worker:{name}"] = "ok" if t.is_alive() else "dead"
    return checks


def _respond(checks: dict[str, str]) -> JSONResponse:
    healthy = all(v == "ok" for v in checks.values())
    return JSONResponse(
        {"status": "ok" if healthy else "fail", "version": config.APP_VERSION, "checks": checks},
        status_code=200 if healthy else 503,
    )


@app.get("/health/live")
def liveness():
    """Liveness: bản thân process có chạy đúng không. KHÔNG kiểm tra DB/RabbitMQ, để khi
    hệ thống bên ngoài down thì container không bị restart liên tục. ECS health check dùng endpoint này."""
    return _respond(_process_checks())


@app.get("/health")
def readiness():
    """Readiness: process + kết nối DB/RabbitMQ + version. deploy.sh dùng làm health gate."""
    checks = _process_checks()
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
    return _respond(checks)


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


@app.post("/admin/dlq/{queue}/replay", dependencies=[Depends(require_admin)])
def replay(queue: str, limit: int = Query(100, ge=1, le=10000)):
    try:
        moved = broker.replay_dlq(queue, limit)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return {"queue": queue, "replayed": moved}
