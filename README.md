# Feed Mill Systems Integration on AWS

A demo integration platform for an animal feed mill. It connects an **ERP** (REST), a **legacy truck weighbridge**
(SOAP) and **mixing-line production data** (CSV) through a RabbitMQ middleware layer into PostgreSQL.
It runs locally with Docker Compose or on **AWS** with Terraform (ECS Fargate, RDS, API Gateway).

The ERP and the weighbridge are simulated, and the AWS environment is only created when needed, so there is no
permanent live endpoint.

> The detailed documents under [docs/](docs/ARCHITECTURE.md) and [deploy/aws/](deploy/aws/README.md) are in Vietnamese;
> the [runbook](deploy/RUNBOOK.md) is in English.

## AWS architecture

```mermaid
flowchart LR
    NET((Internet)) -- HTTPS --> APIGW[API Gateway<br/>throttling, access logs]
    subgraph VPC[VPC, 2 Availability Zones]
        LINK[VPC link]
        subgraph PUB[Public subnets, no inbound from the Internet]
            ECS[ECS Fargate<br/>integration service, ETL]
            HOST[EC2<br/>RabbitMQ, mock ERP and weighbridge]
        end
        subgraph DATA[Data subnets, no Internet route]
            RDS[(RDS PostgreSQL)]
        end
    end
    APIGW --> LINK --> ECS & HOST
    ECS -- AMQP, HTTP --> HOST
    ECS -- 5432 --> RDS
    ECS & HOST -- logs --> CW[CloudWatch alarms<br/>SNS]
```

### Network and security

- API Gateway is the only public entry point. No security group accepts inbound traffic from `0.0.0.0/0`.
- Security groups reference each other tier by tier: VPC link → application → database.
- The database subnets have their own route table with no Internet route, and RDS is not publicly accessible.
- The EC2 host is managed through SSM Session Manager, with no SSH. IMDSv2 is required.
- Secrets are generated and kept in SSM Parameter Store. RDS and EBS storage is encrypted.
- ECR image tags are immutable and scanned on push. The container runs as a non-root user.

### Cost

Estimated on-demand prices for `ap-southeast-1`, December 2026:

| Item | USD per month |
|---|---|
| RDS db.t4g.micro + 20 GB gp3 | 21.0 |
| ECS Fargate ARM64, 0.25 vCPU / 0.5 GB | 9.0 |
| EC2 t4g.micro + 10 GB gp3 | 8.7 |
| 2 public IPv4 addresses | 7.3 |
| Private DNS zone, Cloud Map, CloudWatch, API Gateway, ECR | ~1.5 |
| **Total, running continuously** | **~47** |
| Paused with `pause.sh` (storage only) | ~4.5 |

| Choice | Alternative avoided | Trade-off |
|---|---|---|
| Public IPs for outbound traffic, no inbound rules | NAT Gateway, ~$43/month | Production should use private subnets with NAT or VPC endpoints |
| API Gateway + VPC link + Cloud Map | Load balancer, ~$18/month | Fine for demo traffic; 10 requests/s limit configured |
| RabbitMQ on a small EC2 host | Amazon MQ, ~$125/month | Self-managed and single-node |
| Single-AZ RDS | Multi-AZ, about double the cost | No automatic failover |

## Data flow

```mermaid
flowchart LR
    ERP[Mock ERP<br/>REST/JSON] -- poll changes --> P1[erp-poller]
    WB[Mock weighbridge<br/>SOAP/XML] -- GetTickets --> P2[weighbridge-poller]
    P1 & P2 -- publish + confirm --> EX{{feedmill.integration<br/>topic exchange}}
    EX --> Q1[q.sales_order] & Q2[q.weighing_ticket]
    Q1 & Q2 --> C[consumer<br/>map, validate, reconcile]
    C -- temporary error --> R[q.retry.5s<br/>TTL] --> EX
    C -- data error --> DLQ[(*.dlq)]
    C --> DB[(PostgreSQL)]
    C -- DELIVERED --> ERP
    CSV[Mixer CSV export] --> ETL[ETL batch] --> DB
```

Orders are synchronised from the ERP and trucks are weighed. The middleware then compares the net weight with the order
(±0.5% tolerance). A match is written back to the ERP as `DELIVERED`; anything else is flagged as `DEVIATION`.

### Design decisions

- **At-least-once delivery with idempotent consumers.** The watermark only advances after the broker confirms. Upserts use
  `source_changed_at`, so duplicate or late messages never overwrite newer data.
- **Errors are classified.** Temporary errors go to a delayed retry queue without blocking the consumer. Data errors go
  straight to a dead-letter queue with the reason, and can be replayed after a fix.
- **A bad release never touches data.** If the startup self-check fails, no worker starts, `/health` returns 503 and the
  release rolls back.
- **Liveness is separate from readiness.** A short database or broker outage does not make the orchestrator restart the service.
- **Images are immutable.** One version is exactly one build, so a rollback runs the image that was already verified.

## Run locally

```bash
# Unit tests (no Docker needed)
pip install -r requirements.txt
python -m pytest -q

# ETL dry run (no database needed)
PYTHONPATH=src python -m etl.production_etl data/inbox --dry-run

# Whole system
docker compose up -d --build
```

If port 8080 is taken, add `OPS_PORT=18080` to `.env`.

| URL | Description |
|---|---|
| http://localhost:8080/status | Orders, weighing tickets, queues, recent deviations |
| http://localhost:8080/health, `/health/live`, `/metrics`, `/docs` | Ops API |
| http://localhost:15672 | RabbitMQ UI (guest/guest) |
| http://localhost:8001/docs | Mock ERP Swagger |

Admin endpoints (`/admin/*`) need the `X-Admin-Token` header. The local default is `local-dev-token`; change it with
`ADMIN_TOKEN` in `.env`.

## Scenarios

**1. Bad data → dead-letter queue → fix → replay.** About 10% of ERP orders use the unknown unit `BAO`. They land in
`q.sales_order.dlq`, and their weighing tickets follow after 5 retries. Fix the mapping, release, then replay orders first:

```bash
UNIT_ALIASES=BAO:BAG ./deploy/deploy.sh 1.1.0
curl -X POST -H "X-Admin-Token: local-dev-token" localhost:8080/admin/dlq/q.sales_order.dlq/replay
curl -X POST -H "X-Admin-Token: local-dev-token" localhost:8080/admin/dlq/q.weighing_ticket.dlq/replay
```

**2. Unstable ERP → retry with backoff.** Turn failures on while the system is running (`{"fail_rate": 0}` turns them off):

```bash
curl -X POST -H "X-Admin-Token: local-dev-token" -H "Content-Type: application/json" \
  -d '{"fail_rate": 0.4}' localhost:8001/admin/chaos
```

**3. Weight deviations.** About 15% of tickets are 1.5–3% short and appear in `/status` under `recent_deviations`.

**4. Production data ETL.** Invalid rows go to `data/rejects/`. A second run skips files that were already loaded:

```bash
docker compose run --rm etl
```

**5. Failed release → automatic rollback:**

```bash
./deploy/deploy.sh 1.1.0
FAIL_HEALTHCHECK=true ./deploy/deploy.sh 1.2.0     # health gate fails, rolls back to 1.1.0
```

## Run on AWS

```bash
./deploy/aws/up.sh                                   # ~15 minutes: Terraform, image build, wait until healthy
UNIT_ALIASES=BAO:BAG ./deploy/aws/release.sh 1.1.0   # rolling update on ECS
FAIL_HEALTHCHECK=true ./deploy/aws/release.sh 1.2.0  # circuit breaker rolls back
./deploy/aws/pause.sh                                # stop compute and database, keep storage
./deploy/aws/down.sh                                 # delete everything
```

Prerequisites, operations and troubleshooting: [deploy/aws/README.md](deploy/aws/README.md) (Vietnamese).

## Repository layout

```
src/erp_mock/          Mock ERP (REST)
src/weighbridge_mock/  Mock weighbridge (SOAP)
src/integration/       Middleware: connectors, mapping, broker, handlers, database, ops API, self-check, worker
src/etl/               Batch ETL for mixing data
data/inbox/            Sample CSV with deliberate errors
deploy/                Local deploy script and runbook
deploy/aws/            Terraform and scripts: up, release, run-etl, pause, resume, down
docs/                  Architecture diagrams
tests/                 Unit tests
```

## Next steps

Change data capture (Debezium and Kafka) instead of polling, Prometheus and Grafana, CI/CD with GitHub Actions and OIDC,
private subnets with Multi-AZ RDS, and secret rotation.
