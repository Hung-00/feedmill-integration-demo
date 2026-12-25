# Triển khai lên AWS

Chạy toàn bộ demo trên AWS (Singapore, ap-southeast-1) với chi phí ~**$47/tháng** khi chạy liên tục
(~$1.6/ngày), ~$4.5/tháng khi tạm dừng. Sơ đồ và lý do chọn từng dịch vụ:
[docs/ARCHITECTURE.md](../../docs/ARCHITECTURE.md#5-kiến-trúc-trên-aws).

| Thành phần | Dịch vụ AWS |
|---|---|
| Integration service | ECS Fargate ARM64, rolling update + deployment circuit breaker |
| Database | RDS PostgreSQL 16 (db.t4g.micro, mã hoá) |
| RabbitMQ + mock ERP + mock trạm cân | EC2 t4g.micro chạy Docker (không SSH, quản trị qua SSM) |
| Cửa vào HTTPS | API Gateway HTTP API → VPC link → Cloud Map |
| ETL batch | ECS task chạy theo lệnh |
| Bí mật | SSM Parameter Store (SecureString) |
| Giám sát | CloudWatch Logs + metric filter + alarm → SNS |
| Hạ tầng | Terraform (state local, đã gitignore) |

## Chuẩn bị

- AWS CLI v2 đã đăng nhập (`aws sts get-caller-identity`), Terraform >= 1.6, Docker có `buildx`
  (Docker Desktop đã kèm giả lập arm64), Python >= 3.9, `curl`. Trên Windows chạy script bằng Git Bash.
- Quyền IAM đủ tạo VPC/EC2/RDS/ECS/IAM role (vd. AdministratorAccess trên tài khoản cá nhân).
- **Quota VPC:** mỗi region mặc định tối đa 5 VPC. Nếu đã đủ, triển khai vào VPC có sẵn:
  `cp terraform/terraform.tfvars.example terraform/terraform.tfvars` rồi điền `existing_vpc_id`
  và `subnet_netnum_offset` (xem chú thích trong file).

## Dựng môi trường (~15 phút)

```bash
./deploy/aws/up.sh     # tạo ECR → build + push image 1.0.0 (arm64) → terraform apply → chờ healthy
```

| URL (`terraform -chdir=deploy/aws/terraform output -raw api_url`) | Nội dung |
|---|---|
| `<api_url>/status` | Số đơn, phiếu cân, queue, phiếu lệch gần đây |
| `<api_url>/health` · `/health/live` · `/metrics` · `/docs` | Ops API |
| `<api_url>/erp/docs` · `/erp/api/v1/sales-orders` | Mock ERP (chỉ API đọc + chaos được public) |

```bash
export MSYS_NO_PATHCONV=1 PYTHONUTF8=1   # chỉ cần trên Git Bash (Windows), xem ghi chú dưới
API=$(terraform -chdir=deploy/aws/terraform output -raw api_url)
TOKEN=$(aws ssm get-parameter --region ap-southeast-1 --with-decryption \
  --name /feedmill-demo/admin-token --query Parameter.Value --output text | tr -d '\r')
```
Ghi chú cho Git Bash trên Windows: `MSYS_NO_PATHCONV=1` để tên dạng `/feedmill-demo/...`, `/ecs/...` không bị đổi
thành đường dẫn Windows; `PYTHONUTF8=1` để AWS CLI in được log tiếng Việt; `tr -d '\r'` vì AWS CLI ở đó kết thúc
dòng bằng `\r\n` (token dính `\r` sẽ bị trả 401). Các script trong thư mục này đã tự xử lý cả ba.

## Kịch bản demo trên AWS

**1. Luồng chuẩn:** `curl $API/status` vài lần, `sales_orders` và `tickets_ok` tăng dần.

**2. Dữ liệu lỗi → DLQ → cảnh báo → phát hành bản sửa → replay**
```bash
curl -s $API/status | grep dlq                     # ~10% đơn có đơn vị "BAO" vào DLQ
# CloudWatch alarm feedmill-demo-dead-letters chuyển sang ALARM
UNIT_ALIASES=BAO:BAG ./deploy/aws/release.sh 1.1.0
curl -X POST -H "X-Admin-Token: $TOKEN" $API/admin/dlq/q.sales_order.dlq/replay      # đơn trước
curl -X POST -H "X-Admin-Token: $TOKEN" $API/admin/dlq/q.weighing_ticket.dlq/replay  # phiếu cân sau
```

**3. ERP chập chờn → retry/backoff** (bật lỗi lúc đang chạy, không restart gì):
```bash
curl -X POST -H "X-Admin-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"fail_rate": 0.5}' $API/erp/admin/chaos
aws logs tail /ecs/feedmill-demo/integration --region ap-southeast-1 --since 5m --follow   # thấy retry
curl -X POST -H "X-Admin-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"fail_rate": 0}' $API/erp/admin/chaos
```

**4. Phát hành lỗi → circuit breaker tự rollback** (~5-8 phút):
```bash
FAIL_HEALTHCHECK=true ./deploy/aws/release.sh 1.2.0
# task 1.2.0 fail self-check → không chạy worker → unhealthy → ECS rollback về 1.1.0; task 1.1.0 phục vụ suốt quá trình
```

**5. ETL batch:** `./deploy/aws/run-etl.sh` (chạy lại sẽ SKIP vì đã nạp).

## Vận hành

| Việc | Lệnh |
|---|---|
| Phát hành bản mới | `./deploy/aws/release.sh <version>` (thêm `UNIT_ALIASES=...` nếu đổi cấu hình) |
| Rollback chủ động | `./deploy/aws/release.sh <version-cũ>` (image cũ còn trên ECR, không build lại) |
| Xem log | `aws logs tail /ecs/feedmill-demo/integration --region ap-southeast-1 --since 15m` |
| Log RabbitMQ / mock | `aws logs tail /ec2/feedmill-demo/host --region ap-southeast-1 --since 15m` |
| RabbitMQ UI | Cài [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html), rồi `aws ssm start-session --region ap-southeast-1 --target <host_instance_id> --document-name AWS-StartPortForwardingSession --parameters portNumber=15672,localPortNumber=15672` → http://localhost:15672 (user `feedmill`, mật khẩu ở `/feedmill-demo/rabbitmq-password`) |
| Vào shell EC2 host | `aws ssm start-session --region ap-southeast-1 --target <host_instance_id>` |
| Tạm dừng / chạy lại | `./deploy/aws/pause.sh` / `./deploy/aws/resume.sh` (AWS tự bật lại RDS sau 7 ngày) |
| Xoá sạch | `./deploy/aws/down.sh` |

Release do script quản lý (đăng ký revision task definition mới); Terraform chỉ quản lý hạ tầng và bỏ qua
thay đổi `task_definition`/`desired_count` của ECS service, nên `terraform apply` không ghi đè bản đang chạy.

## Xử lý sự cố

| Triệu chứng | Nguyên nhân thường gặp | Cách xử lý |
|---|---|---|
| `up.sh` báo `VpcLimitExceeded` | Region đã đủ 5 VPC | Dùng `existing_vpc_id` (xem Chuẩn bị) hoặc xin tăng quota |
| `/health` có `rabbitmq: fail` ngay sau khi dựng | EC2 host còn đang cài Docker/RabbitMQ (~3 phút) | Chờ; service tự kết nối lại. Log cài đặt: `/var/log/feedmill-bootstrap.log` trên host |
| API Gateway trả 503 `Service Unavailable` | Không có task healthy đăng ký trong Cloud Map | `aws ecs describe-services ... --query 'services[0].events[:5]'` |
| `release.sh` báo rollback | Bản mới fail health check | Xem log task bản mới: `aws logs tail ... --since 15m`, tìm `Self-check không đạt` |
| Alarm `dead-letters` ở trạng thái ALARM | Có message vào DLQ | Log `DEAD_LETTER` cho biết lý do → sửa mapping/dữ liệu → release → replay (sales_order trước) |

## Nếu đưa lên production thì bổ sung

- RDS Multi-AZ, `deletion_protection`, giữ backup lâu hơn; RabbitMQ dạng cluster (hoặc Amazon MQ) trên nhiều AZ.
- Private subnet + NAT Gateway hoặc VPC endpoint thay cho public IP; WAF và custom domain (ACM) trước API Gateway.
- Terraform state trên S3 có khoá; CI/CD (vd. GitHub Actions dùng OIDC, không lưu access key) chạy test → build → release.
- DB user riêng cho ứng dụng với quyền tối thiểu (hiện dùng master user); xoay vòng secret định kỳ.
- Metric ứng dụng (`/metrics`) đẩy về Amazon Managed Prometheus/Grafana; alarm theo số task healthy.
