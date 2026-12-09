# De Heus Integration Demo – Kỹ sư Kết nối & Triển khai hệ thống

Demo mô phỏng bài toán tích hợp tại một nhà máy thức ăn chăn nuôi:
**ERP (đơn bán hàng) ↔ Middleware ↔ Trạm cân xe (legacy SOAP) ↔ Dữ liệu dây chuyền trộn (ETL)**,
kèm quy trình **deploy có health gate, auto-rollback và runbook**, chạy được cả local (Docker Compose)
lẫn trên **AWS** (Terraform, ECS Fargate, RDS, API Gateway).

## Đối chiếu với JD

| Yêu cầu trong JD | Demo ở đâu |
|---|---|
| Tích hợp ứng dụng, database, hệ thống bên thứ 3 qua API/middleware | [src/integration/](src/integration/): ERP REST + trạm cân SOAP → RabbitMQ → PostgreSQL |
| REST, SOAP | [connectors.py](src/integration/connectors.py) (phân loại SOAP Fault client/server để quyết định retry), [erp_mock](src/erp_mock/app.py), [weighbridge_mock](src/weighbridge_mock/app.py) |
| RabbitMQ / Kafka, middle layer | [broker.py](src/integration/broker.py): topic exchange, publisher confirm, retry queue (TTL), DLQ, replay |
| Data mapping, transformation, synchronization | [mapping.py](src/integration/mapping.py): field SAP → canonical, quy đổi BAG/TON → kg; đồng bộ incremental theo watermark |
| ETL tools & phương pháp tích hợp dữ liệu | [production_etl.py](src/etl/production_etl.py): CSV thiết bị → validate → load, file reject, idempotent theo checksum |
| SQL, data modeling | [db.py](src/integration/db.py): schema, upsert idempotent, chống message cũ ghi đè |
| Custom script, hỗ trợ testing & validation | [tests/](tests/): 47 unit test |
| Deployment plan, runbook, rollback | Local: [deploy/deploy.sh](deploy/deploy.sh). AWS: [deploy/aws/release.sh](deploy/aws/release.sh) (rolling update + circuit breaker). [RUNBOOK](deploy/RUNBOOK.md) |
| Tiêu chuẩn bảo mật trong suốt vòng đời triển khai | [docs/ARCHITECTURE.md §7](docs/ARCHITECTURE.md#7-bảo-mật-theo-vòng-đời-triển-khai): container non-root, secrets trong SSM, least privilege, admin token, `defusedxml`, image bất biến |
| Monitoring & troubleshooting | `/health`, `/health/live`, `/metrics` (Prometheus), `/status`, DLQ replay trong [api.py](src/integration/api.py); trên AWS: CloudWatch alarm khi có message vào DLQ |
| Documentation & communication | README này, [kiến trúc](docs/ARCHITECTURE.md), RUNBOOK (tiếng Anh) kèm mẫu thông báo cho stakeholder |
| Docker, cloud (điểm cộng) | [Dockerfile](Dockerfile), [docker-compose.yml](docker-compose.yml), [Terraform cho AWS](deploy/aws/terraform/) |
| ERP & thiết bị ngành thức ăn chăn nuôi (điểm cộng) | ERP kiểu SAP, trạm cân xe, mixer export |

## Kiến trúc

```mermaid
flowchart LR
    ERP[Mock ERP<br/>REST/JSON<br/>SAP fields] -- poll changed_since --> P1[erp-poller]
    WB[Mock trạm cân<br/>SOAP/XML legacy] -- GetTickets --> P2[weighbridge-poller]
    P1 & P2 -- publish + confirm --> EX{{deheus.integration<br/>topic exchange}}
    EX --> Q1[q.sales_order] & Q2[q.weighing_ticket]
    Q1 & Q2 --> C[consumer<br/>map · validate · reconcile]
    C -- lỗi tạm thời --> R[q.retry.5s<br/>TTL] --> EX
    C -- lỗi dữ liệu --> DLQ[(*.dlq)]
    C --> DB[(PostgreSQL)]
    C -- DELIVERED --> ERP
    CSV[Mixer CSV export] --> ETL[ETL batch] --> DB
    OPS[Ops API<br/>/health /metrics /status] -.-> C
```

Sơ đồ chi tiết (topology RabbitMQ, sequence đối soát, quy trình deploy, hạ tầng AWS): [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

**Luồng nghiệp vụ:** ERP sinh đơn → middleware đồng bộ vào DB → xe được cân tại trạm cân → middleware
so khối lượng tịnh với đơn (sai lệch cho phép ±0.5%) → nếu khớp thì ghi ngược `DELIVERED` về ERP, nếu không thì gắn cờ `DEVIATION`.

### Các quyết định thiết kế đáng nói khi phỏng vấn
- **At-least-once + idempotent consumer:** watermark chỉ tiến lên sau khi broker confirm. Phía nhận upsert theo `source_changed_at` nên message trùng hoặc đến muộn không ghi đè dữ liệu mới.
- **Phân loại lỗi:** `RetryableError` (ERP down, phiếu cân tới trước đơn) → retry có trễ qua TTL queue, không chặn consumer. `MappingError` → vào thẳng DLQ kèm header `x-error`. SOAP `Client` fault (request sai) → không retry vô ích; `Server` fault → retry.
- **Không mất dữ liệu khi deploy:** message nằm trong queue durable trong lúc thay container.
- **Bản lỗi không được chạm vào dữ liệu:** self-check cấu hình lúc khởi động fail → không chạy poller/consumer, `/health` trả 503 → bị rollback.
- **Health gate gồm cả version:** chỉ coi là deploy thành công khi `/health` = 200 **và** trả về đúng version mới.
- **Liveness tách khỏi readiness:** `/health/live` chỉ hỏi process còn chạy đúng không (dùng cho container health check), `/health` kiểm tra thêm DB/RabbitMQ. DB chập chờn không làm orchestrator giết service liên tục.
- **Image bất biến:** một version là đúng một bản build; deploy lại version cũ thì dùng lại image cũ, không build đè.

## Chạy demo (local)

```bash
# Unit test (không cần Docker)
pip install -r requirements.txt
python -m pytest -q

# ETL dry-run (không cần DB)
PYTHONPATH=src python -m etl.production_etl data/inbox --dry-run

# Toàn bộ hệ thống
docker compose up -d --build
```

Cổng 8080 đã bị chương trình khác chiếm? Thêm `OPS_PORT=18080` vào file `.env` (Compose và `deploy.sh` đều đọc file này).

| URL | Mô tả |
|---|---|
| http://localhost:8080/status | Tổng quan: số đơn, phiếu cân, queue, phiếu lệch gần đây |
| http://localhost:8080/health · `/health/live` · `/metrics` · `/docs` | Ops API |
| http://localhost:15672 | RabbitMQ UI (guest/guest) |
| http://localhost:8001/docs | Swagger của mock ERP |

API quản trị (`/admin/*`) cần header `X-Admin-Token`; local mặc định là `local-dev-token` (đổi bằng `ADMIN_TOKEN` trong `.env`).

## Kịch bản demo

**1. Luồng chuẩn:** mở `/status` và xem `sales_orders`, `tickets_ok` tăng dần.
`docker compose logs -f integration` để xem log mapping và reconcile.

**2. Dữ liệu lỗi → DLQ → sửa → replay (kịch bản đáng giá nhất)**
- Khoảng 10% đơn ERP có đơn vị `BAO` (nhân viên nhập tiếng Việt) → vào `q.sales_order.dlq`; phiếu cân của các đơn đó
  retry 5 lần rồi vào `q.weighing_ticket.dlq`. Log ghi `DEAD_LETTER` kèm lý do; `x-error` xem được trong RabbitMQ UI.
- Sửa bằng cấu hình mapping, deploy bản mới, rồi replay **đơn trước, phiếu cân sau**:
  ```bash
  UNIT_ALIASES=BAO:BAG ./deploy/deploy.sh 1.1.0
  curl -X POST -H "X-Admin-Token: local-dev-token" localhost:8080/admin/dlq/q.sales_order.dlq/replay
  curl -X POST -H "X-Admin-Token: local-dev-token" localhost:8080/admin/dlq/q.weighing_ticket.dlq/replay
  ```

**3. ERP chập chờn → retry/backoff** (bật lỗi lúc đang chạy, không restart ERP nên không mất đơn):
```bash
curl -X POST -H "X-Admin-Token: local-dev-token" -H "Content-Type: application/json" \
  -d '{"fail_rate": 0.4}' localhost:8001/admin/chaos
```
Log hiện các lần retry kèm backoff, metric `http_errors_total` tăng, dữ liệu không mất nhờ watermark. Tắt: `{"fail_rate": 0}`.

**4. Race condition:** phiếu cân có thể tới trước khi đơn kịp đồng bộ → log `chưa được đồng bộ → retry 1/5` → tự khỏi sau vài giây.

**5. Phát hiện lệch cân:** khoảng 15% phiếu thiếu 1.5–3% → `/status.recent_deviations`.

**6. ETL dữ liệu sản xuất:**
```bash
docker compose run --rm etl     # 7 dòng hợp lệ, 4 dòng loại → data/rejects/, 2 cảnh báo chất lượng
docker compose run --rm etl     # chạy lại → SKIP (idempotent theo checksum)
```

**7. Deploy lỗi → auto-rollback:**
```bash
./deploy/deploy.sh 1.1.0                           # thành công
FAIL_HEALTHCHECK=true ./deploy/deploy.sh 1.2.0     # self-check fail, không chạy worker → health gate fail → tự rollback về 1.1.0
```

## Chạy trên AWS

```bash
./deploy/aws/up.sh                                   # ~15 phút: Terraform + build image arm64 + chờ healthy
UNIT_ALIASES=BAO:BAG ./deploy/aws/release.sh 1.1.0   # rolling update trên ECS
FAIL_HEALTHCHECK=true ./deploy/aws/release.sh 1.2.0  # circuit breaker tự rollback
./deploy/aws/pause.sh                                # tạm dừng khi không demo (~$4.5/tháng)
```

Chi phí ~$47/tháng khi chạy liên tục. Chi tiết, kịch bản và vận hành: [deploy/aws/README.md](deploy/aws/README.md).

## Cấu trúc

```
src/erp_mock/          Mock ERP (REST, field SAP)
src/weighbridge_mock/  Mock trạm cân (SOAP)
src/integration/       Middleware: connectors, mapping, broker, handlers, db, ops api, selfcheck, worker
src/etl/               ETL batch dữ liệu mẻ trộn
data/inbox/            File CSV mẫu (có dòng lỗi cố ý)
deploy/                deploy.sh (local) + RUNBOOK.md
deploy/aws/            Terraform + script up / release / run-etl / pause / resume / down
docs/                  Kiến trúc (sơ đồ Mermaid)
tests/                 Unit test
```

## Hướng mở rộng (nếu được hỏi)
Thay polling bằng CDC (Debezium → Kafka); Prometheus + Grafana thay cho metric filter trên log; Kubernetes với
readiness probe = `/health`, liveness probe = `/health/live`; CI/CD (GitHub Actions + OIDC) chạy test → build →
release; contract test với hệ thống của bên thứ 3; quản lý secrets có xoay vòng (Secrets Manager / Vault).
