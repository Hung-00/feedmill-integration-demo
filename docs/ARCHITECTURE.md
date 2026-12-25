# Kiến trúc

Tài liệu này mô tả kiến trúc của demo theo 4 góc nhìn: luồng nghiệp vụ, cách middleware xử lý message và lỗi,
quy trình triển khai, và hạ tầng chạy trên AWS. Sơ đồ viết bằng Mermaid nên GitHub hiển thị trực tiếp.

- [1. Tổng quan luồng dữ liệu](#1-tổng-quan-luồng-dữ-liệu)
- [2. Topology RabbitMQ: retry có trễ và DLQ](#2-topology-rabbitmq-retry-có-trễ-và-dlq)
- [3. Trình tự đồng bộ đơn hàng và đối soát phiếu cân](#3-trình-tự-đồng-bộ-đơn-hàng-và-đối-soát-phiếu-cân)
- [4. Triển khai local: health gate và auto-rollback](#4-triển-khai-local-health-gate-và-auto-rollback)
- [5. Kiến trúc trên AWS](#5-kiến-trúc-trên-aws)
- [6. Phát hành trên AWS: rolling update và circuit breaker](#6-phát-hành-trên-aws-rolling-update-và-circuit-breaker)
- [7. Bảo mật theo vòng đời triển khai](#7-bảo-mật-theo-vòng-đời-triển-khai)

## 1. Tổng quan luồng dữ liệu

```mermaid
flowchart LR
    subgraph SRC["Hệ thống nguồn"]
        ERP["Mock ERP<br/>REST/JSON, field kiểu SAP"]
        WB["Mock trạm cân<br/>SOAP/XML legacy"]
        CSV["File CSV<br/>xuất từ máy trộn"]
    end
    subgraph MW["Integration service (1 process, 3 thread + Ops API)"]
        P1["erp-poller<br/>incremental theo watermark"]
        P2["weighbridge-poller<br/>SOAP GetTickets"]
        C["consumer<br/>map · validate · reconcile"]
        OPS["Ops API<br/>/health · /health/live · /metrics<br/>/status · /admin/dlq/replay"]
    end
    MQ{{"RabbitMQ<br/>topic exchange · retry · DLQ"}}
    DB[("PostgreSQL")]
    ETL["ETL batch"]

    ERP -- "GET changed_since" --> P1
    WB -- "SOAP GetTickets(SinceTicketNo)" --> P2
    P1 & P2 -- "publish + confirm" --> MQ
    MQ --> C
    C -- "upsert idempotent" --> DB
    C -- "ghi ngược DELIVERED" --> ERP
    CSV --> ETL -- "validate · load · reject file" --> DB
    OPS -.-> MQ & DB
```

| Thành phần | Vai trò | Điểm đáng chú ý |
|---|---|---|
| erp-poller | Kéo đơn thay đổi từ ERP | Watermark chỉ tiến sau khi RabbitMQ xác nhận (publisher confirm) → không mất đơn khi crash |
| weighbridge-poller | Gọi SOAP lấy phiếu cân mới | `soap:Client` fault = request sai → không retry; `soap:Server` fault / HTTP 5xx → retry có backoff |
| consumer | Mapping SAP → canonical, đối soát khối lượng | Lỗi tạm thời → retry queue; lỗi dữ liệu → DLQ; upsert theo `source_changed_at` nên message trùng/đến muộn không ghi đè dữ liệu mới |
| Ops API | Giám sát và vận hành | `/health/live` (process sống?) tách khỏi `/health` (kèm DB, RabbitMQ); API quản trị cần `X-Admin-Token` |
| ETL batch | Nạp dữ liệu mẻ trộn từ file CSV | Idempotent theo checksum file; dòng lỗi ghi ra file reject, không chặn cả file |

## 2. Topology RabbitMQ: retry có trễ và DLQ

```mermaid
flowchart LR
    PUB["pollers"] -- "erp.sales_order.changed<br/>weighbridge.ticket.created" --> EX{{"feedmill.integration<br/>topic"}}
    EX --> QS["q.sales_order"]
    EX --> QT["q.weighing_ticket"]
    QS & QT --> CON["consumer"]
    CON -- "RetryableError<br/>(lần thứ 1-5)" --> RX{{"feedmill.retry"}}
    RX --> RQ["q.retry.5s<br/>TTL 5 giây"]
    RQ -- "hết TTL: dead-letter<br/>về exchange chính" --> EX
    CON -- "MappingError hoặc<br/>hết 5 lần retry" --> DLX{{"feedmill.dlx"}}
    DLX --> DS["q.sales_order.dlq"]
    DLX --> DT["q.weighing_ticket.dlq"]
    DS & DT -. "POST /admin/dlq/{queue}/replay<br/>(sau khi đã sửa mapping/dữ liệu)" .-> EX
```

- Retry bằng queue có TTL thay vì `sleep` trong consumer: consumer không bị chặn, các message khác vẫn chạy.
- Mọi lần publish (kể cả retry và dead-letter) đều dùng publisher confirm và `mandatory`: nếu không route được thì
  báo lỗi chứ không âm thầm mất message.
- Log `DEAD_LETTER` ghi rõ route và lý do. Trên AWS, CloudWatch đếm dòng log này để bật cảnh báo.
- Thứ tự replay: **q.sales_order.dlq trước, q.weighing_ticket.dlq sau**, vì phiếu cân cần đơn hàng đã có trong DB.

## 3. Trình tự đồng bộ đơn hàng và đối soát phiếu cân

```mermaid
sequenceDiagram
    autonumber
    participant ERP as Mock ERP
    participant P as pollers
    participant Q as RabbitMQ
    participant C as consumer
    participant DB as PostgreSQL

    P->>ERP: GET /api/v1/sales-orders?changed_since=watermark
    ERP-->>P: đơn mới/đổi (VBELN, KWMENG, VRKME...)
    P->>Q: publish erp.sales_order.changed
    Q-->>P: confirm
    P->>DB: tiến watermark
    Q->>C: đơn hàng
    C->>C: map field SAP, quy đổi BAG/TON → kg
    C->>DB: upsert đơn (bỏ qua nếu bản cũ hơn)
    Note over P: xe được cân → phiếu mới ở trạm cân (SOAP)
    P->>Q: publish weighbridge.ticket.created
    Q->>C: phiếu cân
    alt đơn chưa kịp đồng bộ (race)
        C->>Q: retry sau 5 giây (tối đa 5 lần)
    else lệch trong ±0.5%
        C->>DB: phiếu OK
        C->>ERP: POST status DELIVERED
    else lệch quá ±0.5%
        C->>DB: phiếu DEVIATION (chờ kho kiểm tra)
    end
```

## 4. Triển khai local: health gate và auto-rollback

[deploy/deploy.sh](../deploy/deploy.sh) trên Docker Compose:

```mermaid
flowchart TD
    A["./deploy/deploy.sh 1.1.0"] --> B{"RabbitMQ, PostgreSQL<br/>healthy?"}
    B -- không --> X1["Dừng, chưa thay đổi gì"]
    B -- có --> C{"Image 1.1.0<br/>đã có?"}
    C -- có --> E["Dùng lại<br/>(tag bất biến)"]
    C -- chưa --> D["docker build"]
    D & E --> F["pg_dump backup"]
    F --> G["Thay container<br/>(message chờ trong queue durable)"]
    G --> H{"/health = 200 và đúng version<br/>trong 60 giây?"}
    H -- có --> OK["Ghi IMAGE_TAG, UNIT_ALIASES vào .env"]
    H -- không --> RB["Rollback về bản trước"]
    RB --> H2{"Bản cũ healthy?"}
    H2 -- có --> X2["Báo thất bại, hệ thống ổn định"]
    H2 -- không --> X3["ROLLBACK THẤT BẠI → escalate"]
```

Bản phát hành lỗi bị chặn ngay lúc khởi động: self-check cấu hình fail thì service **không chạy poller/consumer**
(không chạm vào dữ liệu) và `/health` trả 503, nên health gate rollback trước khi có thiệt hại.

## 5. Kiến trúc trên AWS

Hạ tầng viết bằng Terraform trong [deploy/aws/terraform/](../deploy/aws/terraform/), region Singapore (ap-southeast-1).
Hướng dẫn vận hành: [deploy/aws/README.md](../deploy/aws/README.md).

```mermaid
flowchart LR
    U["Người dùng<br/>HTTPS"] --> APIGW["API Gateway HTTP API<br/>throttle 10 rps · access log"]
    DEV["Máy dev / CI<br/>release.sh"] -- "buildx arm64" --> ECR["ECR<br/>tag bất biến · scan on push"]

    subgraph VPC["VPC · ap-southeast-1"]
        LINK["VPC link"]
        CM["Cloud Map<br/>feedmill.internal"]
        subgraph PUB["Public subnets: không mở inbound từ Internet"]
            ECS["ECS Fargate ARM64<br/>integration service<br/>rolling update + circuit breaker"]
            ETLT["ECS task ETL<br/>chạy theo lệnh"]
            HOST["EC2 t4g.micro<br/>RabbitMQ · mock ERP · mock trạm cân"]
        end
        subgraph DATA["Data subnets: không có route ra Internet"]
            RDS[("RDS PostgreSQL 16<br/>db.t4g.micro · mã hoá")]
        end
    end

    APIGW --> LINK
    LINK -- "/* → :8080" --> ECS
    LINK -- "/erp/* → :8001" --> HOST
    LINK -. "tra IP:port" .-> CM
    ECS -- "AMQP 5672 · HTTP 8001/8002" --> HOST
    ECS & ETLT -- "5432 · TLS" --> RDS
    ECR -. "pull image" .-> ECS & HOST
    SSM["SSM Parameter Store<br/>SecureString"] -. "secrets lúc khởi động" .-> ECS
    ECS & HOST -- "log" --> CW["CloudWatch Logs<br/>metric filter → alarm → SNS"]
```

| Docker Compose (local) | AWS | Lý do chọn |
|---|---|---|
| `integration` | ECS Fargate ARM64 (0.25 vCPU, 0.5 GB) | Không quản lý server; circuit breaker có sẵn rollback tự động |
| `postgres` | RDS PostgreSQL 16 (db.t4g.micro) | Backup, vá lỗi, mã hoá do AWS quản lý |
| `rabbitmq` | RabbitMQ 3.13 trên EC2 t4g.micro | Amazon MQ nhỏ nhất ở Singapore là mq.m7g.medium (~$125/tháng), vượt ngân sách |
| `erp`, `weighbridge` | Container trên cùng EC2 host | Đóng vai hệ thống bên ngoài, không phải thứ team mình deploy |
| `etl` (profile tools) | ECS task chạy theo lệnh (`run-etl.sh`) | Trả tiền theo giây chạy |
| Port 8080 trên máy | API Gateway HTTP API + VPC link + Cloud Map | HTTPS, throttling, access log; rẻ hơn Load Balancer (~$18/tháng) |
| `.env` (IMAGE_TAG) | Revision task definition của ECS service | Nguồn sự thật về bản đang chạy nằm trên AWS |

Không dùng NAT Gateway (~$43/tháng): task và host có public IP để đi ra (kéo image, đọc SSM) nhưng security group
không mở cổng nào từ Internet, mọi truy cập vào đều phải qua API Gateway.

Chi phí ước tính (giá on-demand ap-southeast-1, tháng 12/2026):

| Hạng mục | $/tháng |
|---|---|
| RDS db.t4g.micro + 20 GB gp3 | 21.0 |
| ECS Fargate ARM64 0.25 vCPU / 0.5 GB | 9.0 |
| EC2 t4g.micro + 10 GB gp3 | 8.7 |
| 2 public IPv4 (task + host) | 7.3 |
| Route 53 private zone, Cloud Map, CloudWatch, API Gateway, ECR | ~1.5 |
| **Tổng khi chạy liên tục** | **~47** (≈ $1.6/ngày) |
| Khi đã `pause.sh` (chỉ còn lưu trữ) | ~4.5 |

## 6. Phát hành trên AWS: rolling update và circuit breaker

[deploy/aws/release.sh](../deploy/aws/release.sh) là bản tương đương `deploy.sh` trên AWS. Health gate và rollback
do ECS đảm nhiệm, bản cũ vẫn phục vụ cho tới khi bản mới healthy:

```mermaid
sequenceDiagram
    participant R as release.sh
    participant ECR
    participant ECS
    participant Old as Task bản cũ
    participant New as Task bản mới

    R->>ECR: build arm64 + push (tag đã có thì dùng lại)
    R->>ECS: đăng ký task definition mới (image + cấu hình)
    R->>ECS: update-service
    ECS->>New: khởi động, Old vẫn chạy
    alt /health/live OK
        ECS->>Old: dừng → deployment COMPLETED
        R->>R: xác nhận /health đúng version, cập nhật task ETL
    else self-check fail → unhealthy nhiều lần
        ECS->>ECS: circuit breaker → deployment FAILED
        ECS->>Old: rollback về bản chạy tốt gần nhất
        R->>R: báo đã rollback, exit 1
    end
```

Health check của container dùng `/health/live` (liveness) chứ không phải `/health` (readiness): DB hay RabbitMQ chập
chờn thì task vẫn sống và tự kết nối lại, không bị ECS giết rồi khởi động lại liên tục.

## 7. Bảo mật theo vòng đời triển khai

| Giai đoạn | Biện pháp |
|---|---|
| Code | `defusedxml` khi parse XML từ hệ thống ngoài (chặn XML bomb, XXE); validate dữ liệu đầu vào khi mapping |
| Build | Image chạy bằng user thường (uid 10001); `.dockerignore` loại `.env`, dữ liệu vận hành, thư mục deploy; ECR quét CVE khi push |
| Lưu trữ artifact | Tag image bất biến: một version luôn là đúng một bản build, rollback chắc chắn đúng bản cũ |
| Bí mật | Mật khẩu sinh ngẫu nhiên, lưu SSM SecureString (mã hoá KMS), ECS inject lúc khởi động; không nằm trong image, task definition hay Git |
| Mạng | Không security group nào mở từ Internet; RDS ở subnet không có route ra ngoài; chỉ API Gateway là cửa vào |
| Truy cập | IAM least privilege: execution role chỉ đọc đúng 3 secret; EC2 không SSH, quản trị qua SSM Session Manager, IMDSv2 bắt buộc |
| Vận hành | API quản trị (`/admin/*`) cần `X-Admin-Token`, so sánh hằng thời gian; API Gateway giới hạn 10 request/giây; access log đầy đủ |
| Phát hành | Self-check chặn bản lỗi trước khi chạm dữ liệu; backup DB trước deploy (local); rollback tự động |
