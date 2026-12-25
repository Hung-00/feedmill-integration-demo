#!/usr/bin/env bash
# Bật lại môi trường đã pause (~5-8 phút, chủ yếu chờ RDS)
source "$(dirname "$0")/lib.sh"
need aws curl
load_outputs

log "Bật lại DB và EC2 host"
aws rds start-db-instance --db-instance-identifier "$DB_ID" >/dev/null 2>&1 || log "   RDS đang chạy hoặc đang khởi động"
aws ec2 start-instances --instance-ids "$HOST_ID" >/dev/null
aws ec2 wait instance-running --instance-ids "$HOST_ID"
log "   EC2 host running (Docker tự chạy lại RabbitMQ + mock, IP private giữ nguyên)"
aws rds wait db-instance-available --db-instance-identifier "$DB_ID"
log "   RDS available"

aws ecs update-service --cluster "$CLUSTER" --service "$SERVICE" --desired-count 1 >/dev/null
td="$(awst ecs describe-services --cluster "$CLUSTER" --services "$SERVICE" --query 'services[0].taskDefinition')"
image="$(awst ecs describe-task-definition --task-definition "$td" --query 'taskDefinition.containerDefinitions[0].image')"
version="${image##*:}"
log "   ECS integration → 1 task ($version)"
wait_api_healthy "$version" 600 || fail "Chưa healthy – xem log: aws logs tail $LOG_GROUP_APP --since 15m"
log "✅ Đã chạy lại: $API_URL/status"
