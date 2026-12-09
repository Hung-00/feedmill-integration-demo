# Hàm dùng chung cho deploy/aws/*.sh (source, không chạy trực tiếp)
set -euo pipefail

export MSYS_NO_PATHCONV=1  # Git Bash trên Windows: không tự đổi "/feedmill-demo/..." thành đường dẫn Windows
export AWS_PAGER=""        # AWS CLI không mở trình xem (less) giữa script
export PYTHONUTF8=1        # AWS CLI trên Windows in được log tiếng Việt (mặc định cp1252 → lỗi 'charmap')

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
TF_DIR="deploy/aws/terraform"  # đường dẫn tương đối: terraform.exe trên Windows không hiểu dạng /d/...

log()  { echo "[$(date +%H:%M:%S)] $*"; }
fail() { log "❌ $*"; exit 1; }
need() { for c in "$@"; do command -v "$c" >/dev/null 2>&1 || fail "Thiếu công cụ: $c"; done; }

# python3 trên Windows có thể chỉ là shortcut mở Microsoft Store → thử chạy thật
PY=""
for candidate in python3 python; do
  if "$candidate" -c "import sys; assert sys.version_info >= (3, 9)" >/dev/null 2>&1; then PY="$candidate"; break; fi
done
[[ -n "$PY" ]] || fail "Cần Python >= 3.9"

tf()     { terraform -chdir="$TF_DIR" "$@"; }
tf_out() { tf output -raw "$1" | tr -d '\r'; }
awst()   { aws "$@" --output text | tr -d '\r'; }  # AWS CLI, kết quả dạng text không có \r

load_outputs() {
  [[ -f "$TF_DIR/terraform.tfstate" ]] || fail "Chưa có hạ tầng: chạy ./deploy/aws/up.sh trước"
  REGION="$(tf_out region)"
  export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"
  API_URL="$(tf_out api_url)"
  REPO="$(tf_out ecr_repository_url)"
  CLUSTER="$(tf_out ecs_cluster)"
  SERVICE="$(tf_out ecs_service)"
  APP_FAMILY="$(tf_out integration_task_family)"
  ETL_FAMILY="$(tf_out etl_task_family)"
  SUBNETS="$(tf_out app_subnet_ids)"
  APP_SG="$(tf_out app_security_group_id)"
  HOST_ID="$(tf_out host_instance_id)"
  DB_ID="$(tf_out db_instance_id)"
  ADMIN_TOKEN_PARAM="$(tf_out admin_token_parameter)"
  LOG_GROUP_APP="$(tf_out log_group_integration)"
  LOG_GROUP_ETL="$(tf_out log_group_etl)"
}

admin_token() { awst ssm get-parameter --with-decryption --name "$ADMIN_TOKEN_PARAM" --query Parameter.Value; }

image_exists() {  # $1 = tag
  aws ecr describe-images --repository-name "${REPO#*/}" --image-ids "imageTag=$1" >/dev/null 2>&1
}

push_image() {  # $1 = version. Build image ARM64 (Graviton) và push; tag đã có thì dùng lại (tag bất biến)
  if image_exists "$1"; then
    log "   image $REPO:$1 đã có trên ECR → dùng lại, không build đè"
    return
  fi
  log "   build linux/arm64 + push $REPO:$1"
  awst ecr get-login-password | docker login --username AWS --password-stdin "${REPO%%/*}" >/dev/null
  docker buildx build --platform linux/arm64 --provenance=false --sbom=false \
    --build-arg "APP_VERSION=$1" -t "$REPO:$1" --push . \
    || fail "Build/push image lỗi – chưa thay đổi gì trên AWS"
}

health_body() { curl -sS --max-time 10 "$API_URL/health" 2>/dev/null || true; }

wait_api_healthy() {  # $1 = version mong đợi, $2 = timeout (giây)
  local deadline=$((SECONDS + ${2:-300})) body=""
  while (( SECONDS < deadline )); do
    body="$(health_body)"
    if [[ "$body" == *"\"version\":\"$1\""* && "$body" == *'"status":"ok"'* ]]; then
      log "   health: $body"
      return 0
    fi
    sleep 5
  done
  log "   health cuối cùng: ${body:-không phản hồi}"
  return 1
}

register_taskdef() {  # $1 = family hoặc ARN gốc, $2 = image, các tham số còn lại = --set NAME=VALUE
  local base="$1" image="$2"; shift 2
  local cur="deploy/aws/.taskdef-current.json" new="deploy/aws/.taskdef-new.json"
  aws ecs describe-task-definition --task-definition "$base" --output json > "$cur"
  "$PY" deploy/aws/taskdef.py "$cur" --image "$image" "$@" > "$new"
  awst ecs register-task-definition --cli-input-json "file://$new" --query taskDefinition.taskDefinitionArn
  rm -f "$cur" "$new"
}
