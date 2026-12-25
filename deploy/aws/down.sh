#!/usr/bin/env bash
# Xoá TOÀN BỘ hạ tầng AWS của demo (DB, image, log). Không thể hoàn tác.
#   ./deploy/aws/down.sh                  # hỏi xác nhận
#   AUTO_APPROVE=1 ./deploy/aws/down.sh
source "$(dirname "$0")/lib.sh"
need aws terraform
load_outputs

if [[ "${AUTO_APPROVE:-}" != 1 ]]; then
  read -r -p "Xoá TOÀN BỘ hạ tầng AWS của demo (gồm database và image)? Gõ 'destroy' để xác nhận: " answer
  [[ "$answer" == destroy ]] || fail "Đã huỷ, chưa xoá gì"
fi

tf destroy -input=false -auto-approve

log "Huỷ các task definition do release.sh đăng ký (Terraform không quản lý)"
for family in "$APP_FAMILY" "$ETL_FAMILY"; do
  for arn in $(awst ecs list-task-definitions --family-prefix "$family" --status ACTIVE --query 'taskDefinitionArns[]'); do
    aws ecs deregister-task-definition --task-definition "$arn" >/dev/null
    aws ecs delete-task-definitions --task-definitions "$arn" >/dev/null 2>&1 || true
  done
done
log "✅ Đã xoá sạch. Kiểm tra lại trong Billing sau vài giờ."
