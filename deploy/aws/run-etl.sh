#!/usr/bin/env bash
# Chạy ETL batch (file CSV mẻ trộn) dưới dạng ECS task một lần, cùng image với integration service.
# Chạy lại an toàn: file đã nạp sẽ được bỏ qua (SKIP).
source "$(dirname "$0")/lib.sh"
need aws
load_outputs

log "Chạy ETL: ECS task Fargate ARM64 ($ETL_FAMILY)"
task_arn="$(awst ecs run-task --cluster "$CLUSTER" --task-definition "$ETL_FAMILY" --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$APP_SG],assignPublicIp=ENABLED}" \
  --query 'tasks[0].taskArn')"
[[ "$task_arn" == arn:* ]] || fail "Không khởi chạy được task: $task_arn"
task_id="${task_arn##*/}"

log "   task $task_id: chờ chạy xong (~1 phút)"
aws ecs wait tasks-stopped --cluster "$CLUSTER" --tasks "$task_arn"
read -r exit_code reason <<<"$(awst ecs describe-tasks --cluster "$CLUSTER" --tasks "$task_arn" \
  --query 'tasks[0].[containers[0].exitCode, stoppedReason]')"

log "   log của task:"
aws logs tail "$LOG_GROUP_ETL" --log-stream-names "etl/etl/$task_id" --since 1h --format short || true
[[ "$exit_code" == 0 ]] || fail "ETL lỗi: exit code $exit_code ($reason)"
log "✅ ETL xong"
