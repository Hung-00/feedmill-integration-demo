import os

APP_VERSION = os.getenv("APP_VERSION", "dev")

ERP_URL = os.getenv("ERP_URL", "http://localhost:8001")
WEIGHBRIDGE_URL = os.getenv("WEIGHBRIDGE_URL", "http://localhost:8002")
RABBITMQ_URL = os.getenv("RABBITMQ_URL", "amqp://guest:guest@localhost:5672/%2F")
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://feedmill:feedmill@localhost:5433/integration")

POLL_INTERVAL = float(os.getenv("POLL_INTERVAL", "5"))
RECONCILE_TOLERANCE_PCT = float(os.getenv("RECONCILE_TOLERANCE_PCT", "0.5"))

# Dạng "BAO:BAG,BICH:BAG" – ánh xạ đơn vị nhập sai/địa phương về đơn vị chuẩn
UNIT_ALIASES = {
    alias.strip().upper(): target.strip().upper()
    for pair in os.getenv("UNIT_ALIASES", "").split(",")
    if ":" in pair
    for alias, target in [pair.split(":", 1)]
}

# Giả lập bản phát hành lỗi để demo auto-rollback (self-check lúc khởi động sẽ fail)
FAIL_HEALTHCHECK = os.getenv("FAIL_HEALTHCHECK", "false").lower() == "true"

# Token cho các API quản trị /admin/* (header X-Admin-Token). Để trống = tắt các API này.
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
