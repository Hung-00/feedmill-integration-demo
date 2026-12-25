#!/usr/bin/env bash
# Deploy integration service (local, Docker Compose) với health gate và auto-rollback.
#
#   ./deploy/deploy.sh <version>                          # deploy bình thường
#   UNIT_ALIASES=BAO:BAG ./deploy/deploy.sh 1.1.0         # deploy kèm thay đổi cấu hình
#   FAIL_HEALTHCHECK=true ./deploy/deploy.sh 1.2.0        # giả lập bản lỗi → tự rollback
#
# Các bước: pre-check → build (tag bất biến) → backup DB → deploy → health gate → (thành công | rollback)
# Bản đang chạy được lưu trong .env (IMAGE_TAG, UNIT_ALIASES). Docker Compose tự đọc file này, nên
# lệnh `docker compose up -d` về sau (vd. sau khi khởi động lại máy) vẫn giữ đúng bản đã deploy.
set -euo pipefail
cd "$(dirname "$0")/.."

VERSION="${1:?Cách dùng: deploy.sh <version>}"
ENV_FILE=".env"
HEALTH_TIMEOUT=60
IMAGE="feedmill/integration:$VERSION"

env_get() { { grep -E "^$1=" "$ENV_FILE" 2>/dev/null || true; } | tail -n 1 | cut -d= -f2- | tr -d '\r'; }
env_set() {  # cập nhật 1 biến trong .env, giữ nguyên các dòng khác
  { grep -vE "^$1=" "$ENV_FILE" 2>/dev/null || true; echo "$1=$2"; } > "$ENV_FILE.tmp"
  mv "$ENV_FILE.tmp" "$ENV_FILE"
}

OPS_PORT="${OPS_PORT:-$(env_get OPS_PORT)}"
HEALTH_URL="http://localhost:${OPS_PORT:-8080}/health"

PREV_VERSION="$(env_get IMAGE_TAG)"
PREV_VERSION="${PREV_VERSION:-dev}"
PREV_ALIASES="$(env_get UNIT_ALIASES)"
NEW_ALIASES="${UNIT_ALIASES-$PREV_ALIASES}"
backup=""

log()  { echo "[$(date +%H:%M:%S)] $*"; }
fail() { log "❌ $*"; exit 1; }

wait_healthy() {  # $1 = version mong đợi
  local deadline=$((SECONDS + HEALTH_TIMEOUT)) body
  while (( SECONDS < deadline )); do
    if body="$(curl -fsS --max-time 5 "$HEALTH_URL" 2>/dev/null)" && [[ "$body" == *"\"version\":\"$1\""* ]]; then
      log "   health: $body"
      return 0
    fi
    sleep 3
  done
  log "   health cuối cùng: $(curl -sS --max-time 5 "$HEALTH_URL" 2>/dev/null || echo 'không phản hồi')"
  return 1
}

start_integration() {  # $1 = version, $2 = unit aliases, $3 = FAIL_HEALTHCHECK
  IMAGE_TAG="$1" UNIT_ALIASES="$2" FAIL_HEALTHCHECK="$3" \
    docker compose up -d --no-deps --no-build integration
}

rollback() {
  log "⚠️  $VERSION không đạt → ROLLBACK về $PREV_VERSION"
  docker compose logs --tail 20 integration || true
  if start_integration "$PREV_VERSION" "$PREV_ALIASES" false && wait_healthy "$PREV_VERSION"; then
    fail "Đã rollback về $PREV_VERSION – hệ thống ổn định. Cần điều tra bản $VERSION trước khi thử lại."
  fi
  fail "ROLLBACK THẤT BẠI – escalate ngay theo RUNBOOK mục 5 (backup: ${backup:-không có})"
}

log "=== Deploy integration $PREV_VERSION → $VERSION ==="

log "1/5 Pre-check hạ tầng (RabbitMQ, PostgreSQL)"
for svc in rabbitmq postgres; do
  status="$(docker compose ps --format '{{.Health}}' "$svc" 2>/dev/null || true)"
  [[ "$status" == "healthy" ]] || fail "$svc chưa healthy ($status) – dừng deploy, chưa thay đổi gì"
done

if docker image inspect "$IMAGE" >/dev/null 2>&1; then
  # Không build đè lên tag đã có: tag đó có thể chính là bản dùng để rollback
  log "2/5 Image $IMAGE đã có → dùng lại (tag bất biến: code mới thì tăng version)"
else
  log "2/5 Build image $IMAGE"
  docker build -q -t "$IMAGE" --build-arg "APP_VERSION=$VERSION" . >/dev/null \
    || fail "Build lỗi – dừng deploy, chưa thay đổi gì"
fi

log "3/5 Backup database trước khi deploy"
mkdir -p deploy/backups
backup="deploy/backups/pre-${VERSION}-$(date +%Y%m%d%H%M%S).sql"
docker compose exec -T postgres pg_dump -U feedmill integration > "$backup" \
  || fail "Backup lỗi – dừng deploy, chưa thay đổi gì"
log "   → $backup ($(wc -c < "$backup") bytes)"

# Từ đây trở đi đã thay đổi hệ thống: mọi lỗi đều phải dẫn tới rollback, không được thoát giữa chừng
log "4/5 Triển khai container mới (message chờ trong queue durable trong lúc thay container)"
start_integration "$VERSION" "$NEW_ALIASES" "${FAIL_HEALTHCHECK:-false}" || rollback

log "5/5 Health gate: /health = 200 và đúng version (tối đa ${HEALTH_TIMEOUT}s)"
wait_healthy "$VERSION" || rollback

env_set IMAGE_TAG "$VERSION"
env_set UNIT_ALIASES "$NEW_ALIASES"
log "✅ Deploy $VERSION thành công (đã lưu IMAGE_TAG, UNIT_ALIASES vào .env)"
