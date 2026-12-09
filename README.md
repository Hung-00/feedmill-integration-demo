# De Heus Integration Demo – Kỹ sư Kết nối & Triển khai hệ thống

Demo mô phỏng bài toán tích hợp tại một nhà máy thức ăn chăn nuôi:
**ERP (đơn bán hàng) ↔ Middleware ↔ Trạm cân xe (legacy SOAP) ↔ Dữ liệu dây chuyền trộn (ETL)**,
kèm quy trình **deploy có health gate, auto-rollback và runbook**.

## Đối chiếu với JD

| Yêu cầu trong JD | Demo ở đâu |
|---|---|
| Tích hợp ứng dụng, database, hệ thống bên thứ 3 qua API/middleware | [src/integration/](src/integration/): ERP REST + trạm cân SOAP → RabbitMQ → PostgreSQL |
| REST, SOAP | [connectors.py](src/integration/connectors.py), [erp_mock](src/erp_mock/app.py), [weighbridge_mock](src/weighbridge_mock/app.py) |
| RabbitMQ / Kafka, middle layer | [broker.py](src/integration/broker.py): topic exchange, publisher confirm, retry queue (TTL), DLQ, replay |
| Data mapping, transformation, synchronization | [mapping.py](src/integration/mapping.py): field SAP → canonical, quy đổi BAG/TON → kg; đồng bộ incremental theo watermark |
| ETL tools & phương pháp tích hợp dữ liệu | [production_etl.py](src/etl/production_etl.py): CSV thiết bị → validate → load, file reject, idempotent theo checksum |
| SQL, data modeling | [db.py](src/integration/db.py): schema, upsert idempotent, chống message cũ ghi đè |
| Custom script, hỗ trợ testing & validation | [tests/](tests/): 22 unit test |
| Deployment plan, runbook, rollback | [deploy/deploy.sh](deploy/deploy.sh), [deploy/RUNBOOK.md](deploy/RUNBOOK.md) |
| Monitoring & troubleshooting | `/health`, `/metrics` (Prometheus), `/status`, DLQ replay trong [api.py](src/integration/api.py) |
| Documentation & communication | README này, RUNBOOK (tiếng Anh) kèm mẫu thông báo cho stakeholder |
| Docker (điểm cộng) | [Dockerfile](Dockerfile), [docker-compose.yml](docker-compose.yml) |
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

**Luồng nghiệp vụ:** ERP sinh đơn → middleware đồng bộ vào DB → xe được cân tại trạm cân → middleware
so khối lượng tịnh với đơn (sai lệch cho phép ±0.5%) → nếu khớp thì ghi ngược `DELIVERED` về ERP, nếu không thì gắn cờ `DEVIATION`.

### Các quyết định thiết kế đáng nói khi phỏng vấn
- **At-least-once + idempotent consumer:** watermark chỉ tiến lên sau khi broker confirm. Phía nhận upsert theo `source_changed_at` nên message trùng hoặc đến muộn không ghi đè dữ liệu mới.
- **Phân loại lỗi:** `RetryableError` (ERP down, phiếu cân tới trước đơn) → retry có trễ qua TTL queue, không chặn consumer. `MappingError` → vào thẳng DLQ kèm header `x-error`.
- **Không mất dữ liệu khi deploy:** message nằm trong queue durable trong lúc thay container.
- **Health gate gồm cả version:** chỉ coi là deploy thành công khi `/health` = 200 **và** trả về đúng version mới.

## Chạy demo

```bash
# Unit test (không cần Docker)
pip install -r requirements.txt
python -m pytest -q

# ETL dry-run (không cần DB)
PYTHONPATH=src python -m etl.production_etl data/inbox --dry-run

# Toàn bộ hệ thống
docker compose up -d --build
```

| URL | Mô tả |
|---|---|
| http://localhost:8080/status | Tổng quan: số đơn, phiếu cân, queue, phiếu lệch gần đây |
| http://localhost:8080/health · `/metrics` · `/docs` | Ops API |
| http://localhost:15672 | RabbitMQ UI (guest/guest) |
| http://localhost:8001/docs | Swagger của mock ERP |

## Kịch bản demo

**1. Luồng chuẩn:** mở `/status` và xem `sales_orders`, `tickets_ok` tăng dần.
`docker compose logs -f integration` để xem log mapping và reconcile.

**2. Dữ liệu lỗi → DLQ → sửa → replay (kịch bản đáng giá nhất)**
- Khoảng 10% đơn ERP có đơn vị `BAO` (nhân viên nhập tiếng Việt) → vào `q.sales_order.dlq`. Có thể xem `x-error` trong RabbitMQ UI.
- Sửa bằng cấu hình mapping và deploy bản mới:
  ```bash
  UNIT_ALIASES=BAO:BAG ./deploy/deploy.sh 1.1.0
  curl -X POST localhost:8080/admin/dlq/q.sales_order.dlq/replay
  ```

**3. ERP chập chờn → retry/backoff:** `ERP_FAIL_RATE=0.4 docker compose up -d erp` → log hiện các lần retry, metric `http_errors_total` tăng, không mất dữ liệu nhờ watermark.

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
FAIL_HEALTHCHECK=true ./deploy/deploy.sh 1.2.0     # health gate fail → tự rollback về 1.1.0
```

## Cấu trúc

```
src/erp_mock/          Mock ERP (REST, field SAP)
src/weighbridge_mock/  Mock trạm cân (SOAP)
src/integration/       Middleware: connectors, mapping, broker, handlers, db, ops api, worker
src/etl/               ETL batch dữ liệu mẻ trộn
data/inbox/            File CSV mẫu (có dòng lỗi cố ý)
deploy/                deploy.sh + RUNBOOK.md
tests/                 Unit test mapping & ETL
```

## Hướng mở rộng (nếu được hỏi)
Thay polling bằng CDC (Debezium → Kafka), đặt API Gateway trước Ops API (auth, rate limit), có Prometheus + Grafana và alert khi DLQ > 0, dùng Kubernetes với readiness probe = `/health` cùng rolling update thay cho script, dùng `defusedxml` khi parse XML từ bên ngoài, và quản lý secrets bằng Vault hoặc K8s Secret.
