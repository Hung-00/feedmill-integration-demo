#!/usr/bin/env bash
# Deploy integration service với health-gate và auto-rollback.
#
#   ./deploy/deploy.sh <version>                          # deploy bình thường
#   UNIT_ALIASES=BAO:BAG ./deploy/deploy.sh 1.1.0         # deploy kèm thay đổi cấu hình
#   FAIL_HEALTHCHECK=true ./deploy/deploy.sh 1.2.0-bad    # giả lập bản lỗi → tự rollback
#
# Các bước: pre-check → build → backup DB → deploy → health gate → (thành công | rollback)
set -euo pipefail
cd "$(dirname "$0")/.."

VERSION="${1:?Cách dùng: deploy.sh <version>}"
STATE_FILE="deploy/.current_version"
HEALTH_URL="http://localhost:8080/health"
HEALTH_TIMEOUT=60
PREV_VERSION="$(cat "$STATE_FILE" 2>/dev/null || echo dev)"
PREV_ALIASES="$(cat "$STATE_FILE.aliases" 2>/dev/null || echo "")"
NEW_ALIASES="${UNIT_ALIASES-$PREV_ALIASES}"

log()  { echo "[$(date +%H:%M:%S)] $*"; }
fail() { log "❌ $*"; exit 1; }

wait_healthy() {  # $1 = version mong đợi
  local deadline=$((SECONDS + HEALTH_TIMEOUT))
  while (( SECONDS < deadline )); do
    if body="$(curl -fsS "$HEALTH_URL" 2>/dev/null)" && [[ "$body" == *"\"version\":\"$1\""* ]]; then
      log "   health: $body"
      return 0
    fi
    sleep 3
  done
  log "   health cuối cùng: $(curl -sS "$HEALTH_URL" 2>/dev/null || echo 'không phản hồi')"
  return 1
}

log "=== Deploy integration $PREV_VERSION → $VERSION ==="

log "1/5 Pre-check hạ tầng (RabbitMQ, PostgreSQL)"
for svc in rabbitmq postgres; do
  status="$(docker compose ps --format '{{.Health}}' "$svc" 2>/dev/null || true)"
  [[ "$status" == "healthy" ]] || fail "$svc chưa healthy ($status) – dừng deploy"
done

log "2/5 Build image deheus/integration:$VERSION"
docker build -q -t "deheus/integration:$VERSION" --build-arg "APP_VERSION=$VERSION" . >/dev/null

log "3/5 Backup database trước khi deploy"
mkdir -p deploy/backups
backup="deploy/backups/pre-${VERSION}-$(date +%Y%m%d%H%M%S).sql"
docker compose exec -T postgres pg_dump -U deheus integration > "$backup"
log "   → $backup ($(wc -c < "$backup") bytes)"

log "4/5 Triển khai container mới"
IMAGE_TAG="$VERSION" UNIT_ALIASES="$NEW_ALIASES" FAIL_HEALTHCHECK="${FAIL_HEALTHCHECK:-false}" \
  docker compose up -d --no-deps --no-build integration >/dev/null 2>&1

log "5/5 Health gate (tối đa ${HEALTH_TIMEOUT}s)"
if wait_healthy "$VERSION"; then
  echo "$VERSION" > "$STATE_FILE"
  echo "$NEW_ALIASES" > "$STATE_FILE.aliases"
  log "✅ Deploy $VERSION thành công"
  exit 0
fi

log "⚠️  $VERSION không đạt health check → ROLLBACK về $PREV_VERSION"
docker compose logs --tail 20 integration || true
IMAGE_TAG="$PREV_VERSION" UNIT_ALIASES="$PREV_ALIASES" FAIL_HEALTHCHECK=false \
  docker compose up -d --no-deps --no-build integration >/dev/null 2>&1
if wait_healthy "$PREV_VERSION"; then
  fail "Đã rollback về $PREV_VERSION – hệ thống ổn định. Cần điều tra bản $VERSION trước khi thử lại."
fi
fail "ROLLBACK THẤT BẠI – escalate ngay theo RUNBOOK mục 5 (backup: $backup)"
