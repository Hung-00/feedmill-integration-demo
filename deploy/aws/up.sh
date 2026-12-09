#!/usr/bin/env bash
# Dựng môi trường AWS lần đầu (~15 phút, chủ yếu chờ RDS). Chạy lại an toàn (Terraform idempotent).
#
#   ./deploy/aws/up.sh                  # Terraform in kế hoạch và hỏi xác nhận trước khi tạo tài nguyên tính phí
#   AUTO_APPROVE=1 ./deploy/aws/up.sh   # không hỏi (CI)
#   IMAGE_TAG=1.0.0 ./deploy/aws/up.sh  # version ban đầu (mặc định 1.0.0)
source "$(dirname "$0")/lib.sh"
need aws terraform docker curl

VERSION="${IMAGE_TAG:-1.0.0}"
APPROVE_FLAG=""
[[ "${AUTO_APPROVE:-}" == 1 ]] && APPROVE_FLAG="-auto-approve"

log "Tài khoản AWS: $(awst sts get-caller-identity --query Arn)"
tf init -input=false >/dev/null

log "1/4 Tạo ECR repository (cần có trước để push image)"
tf apply -input=false -auto-approve -var "image_tag=$VERSION" \
  -target=aws_ecr_repository.app -target=aws_ecr_lifecycle_policy.app >/dev/null
REPO="$(tf_out ecr_repository_url)"
REGION="$(cut -d. -f4 <<<"$REPO")"  # <account>.dkr.ecr.<region>.amazonaws.com/<name>
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"

log "2/4 Image $VERSION"
push_image "$VERSION"

log "3/4 Terraform: VPC, RDS, EC2 host, ECS, API Gateway, giám sát"
# shellcheck disable=SC2086  # APPROVE_FLAG rỗng thì bỏ qua
tf apply -input=false $APPROVE_FLAG -var "image_tag=$VERSION"

load_outputs
log "4/4 Chờ integration service healthy qua API Gateway (host cần ~2-3 phút để cài Docker + RabbitMQ)"
wait_api_healthy "$VERSION" 900 || fail "Chưa healthy – xem log: aws logs tail $LOG_GROUP_APP --since 15m"

log "✅ Môi trường AWS sẵn sàng"
log "   Ops API : $API_URL/status   (Swagger: $API_URL/docs)"
log "   Mock ERP: $API_URL/erp/docs"
log "   Phát hành bản mới: ./deploy/aws/release.sh <version>   |   Tạm dừng: ./deploy/aws/pause.sh"
