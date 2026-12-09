#!/usr/bin/env bash
# Phát hành integration service lên ECS: build once → rolling update → circuit breaker tự rollback.
# Tương đương deploy/deploy.sh ở local, nhưng health gate + rollback do ECS đảm nhiệm.
#
#   ./deploy/aws/release.sh 1.1.0                          # bản mới, giữ nguyên cấu hình đang chạy
#   UNIT_ALIASES=BAO:BAG ./deploy/aws/release.sh 1.1.0     # kèm thay đổi cấu hình
#   FAIL_HEALTHCHECK=true ./deploy/aws/release.sh 1.2.0    # giả lập bản lỗi → ECS tự rollback
source "$(dirname "$0")/lib.sh"
need aws docker curl
VERSION="${1:?Cách dùng: release.sh <version>}"
load_outputs

service_q() { awst ecs describe-services --cluster "$CLUSTER" --services "$SERVICE" --query "services[0].$1"; }

current_td="$(service_q taskDefinition)"
log "=== Release integration $VERSION (đang chạy: ${current_td##*/}) ==="

log "1/4 Image (build một lần, mọi môi trường dùng chung image này)"
push_image "$VERSION"

log "2/4 Đăng ký task definition mới"
sets=(--set "FAIL_HEALTHCHECK=${FAIL_HEALTHCHECK:-false}")
[[ -n "${UNIT_ALIASES+x}" ]] && sets+=(--set "UNIT_ALIASES=$UNIT_ALIASES")
new_td="$(register_taskdef "$current_td" "$REPO:$VERSION" "${sets[@]}")"
log "   → ${new_td##*/}"

log "3/4 Rolling update: task cũ vẫn chạy cho tới khi task mới healthy"
aws ecs update-service --cluster "$CLUSTER" --service "$SERVICE" --task-definition "$new_td" >/dev/null
started=$SECONDS

log "4/4 Chờ ECS: COMPLETED = thành công | circuit breaker = tự rollback"
last=""
seen_primary=0  # chỉ kết luận rollback sau khi đã thấy bản mới làm PRIMARY (tránh đọc dữ liệu cũ ngay sau update)
deadline=$((SECONDS + 1500))
while (( SECONDS < deadline )); do
  read -r primary_td primary_state <<<"$(service_q "deployments[?status=='PRIMARY'] | [0].[taskDefinition, rolloutState]")"
  [[ "$primary_td" == "$new_td" ]] && seen_primary=1
  progress="$(service_q "deployments[?taskDefinition=='$new_td'] | [0].[rolloutState, runningCount, failedTasks]" | tr '\t' ' ')"
  [[ "$progress" == None ]] && progress="đã rút khỏi service"
  if [[ "$progress" != "$last" ]]; then
    log "   $VERSION: trạng thái/đang chạy/task lỗi = $progress"
    last="$progress"
  fi

  if [[ "$primary_td" == "$new_td" && "$primary_state" == COMPLETED ]]; then
    wait_api_healthy "$VERSION" 120 || fail "ECS báo COMPLETED nhưng /health chưa đúng $VERSION – xem log"
    etl_td="$(register_taskdef "$ETL_FAMILY" "$REPO:$VERSION")"
    log "   ETL dùng cùng image: ${etl_td##*/}"
    log "✅ Release $VERSION thành công sau $((SECONDS - started))s"
    exit 0
  fi

  if (( seen_primary )) && [[ "$primary_td" != "$new_td" && "$primary_td" == arn:* ]]; then
    log "⚠️  $VERSION không healthy → circuit breaker ROLLBACK về ${primary_td##*/}"
    until [[ "$(service_q "deployments[?status=='PRIMARY'] | [0].rolloutState")" == COMPLETED ]]; do
      (( SECONDS < deadline )) || fail "Rollback chưa hoàn tất – kiểm tra ECS console"
      sleep 15
    done
    log "   sự kiện ECS gần nhất:"
    service_q "events[:4].message" | tr '\t' '\n' | sed 's/^/     /'
    log "   health: $(health_body)"
    fail "Đã rollback sau $((SECONDS - started))s – hệ thống ổn định ở ${primary_td##*/}. Điều tra bản $VERSION trước khi thử lại."
  fi
  sleep 15
done
fail "Quá 25 phút chưa xong – kiểm tra ECS console"
