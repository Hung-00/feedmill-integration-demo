#!/usr/bin/env bash
# Tạm dừng môi trường AWS khi không demo, GIỮ NGUYÊN dữ liệu: chỉ còn phí lưu trữ (~$4/tháng).
# Lưu ý: AWS tự bật lại RDS sau 7 ngày dừng.
source "$(dirname "$0")/lib.sh"
need aws
load_outputs

log "Tạm dừng (thứ tự: integration → host → DB, để service không báo lỗi mất kết nối)"
aws ecs update-service --cluster "$CLUSTER" --service "$SERVICE" --desired-count 0 >/dev/null
log "   ECS integration → 0 task"
aws ec2 stop-instances --instance-ids "$HOST_ID" >/dev/null
log "   EC2 host → đang dừng"
if aws rds stop-db-instance --db-instance-identifier "$DB_ID" >/dev/null 2>&1; then
  log "   RDS → đang dừng (AWS tự bật lại sau 7 ngày)"
else
  log "   RDS không ở trạng thái available → bỏ qua"
fi
log "✅ Đã tạm dừng. Chạy lại: ./deploy/aws/resume.sh"
