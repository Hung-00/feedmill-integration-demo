"""Self-check lúc khởi động: chặn bản phát hành/cấu hình lỗi TRƯỚC khi nó chạm vào dữ liệu thật.

Nếu có vấn đề, worker không khởi động poller/consumer, còn /health và /health/live trả 503
→ deploy.sh (local) hoặc ECS circuit breaker (AWS) tự rollback về bản trước.
"""
from .mapping import UNIT_TO_KG


def startup_problems(unit_aliases: dict[str, str], tolerance_pct: float, poll_interval: float,
                     simulate_failure: bool = False) -> list[str]:
    problems = []
    bad = {alias: target for alias, target in unit_aliases.items() if target not in UNIT_TO_KG}
    if bad:
        problems.append(f"UNIT_ALIASES trỏ tới đơn vị không hỗ trợ {bad} (hợp lệ: {sorted(UNIT_TO_KG)})")
    if not 0 < tolerance_pct <= 10:
        problems.append(f"RECONCILE_TOLERANCE_PCT={tolerance_pct} nằm ngoài khoảng (0, 10]")
    if poll_interval <= 0:
        problems.append(f"POLL_INTERVAL={poll_interval} phải > 0")
    if simulate_failure:
        problems.append("giả lập bản phát hành lỗi (FAIL_HEALTHCHECK=true)")
    return problems
