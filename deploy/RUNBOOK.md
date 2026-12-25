# Runbook – Integration Service Deployment

| | |
|---|---|
| **Service** | `integration` (ERP ↔ Weighbridge ↔ Integration DB) |
| **Owner** | Integration & Deployment team |
| **Change window** | Weekdays 12:00–13:00 or after 18:00 (outside truck loading peaks 06:00–11:00) |
| **Rollback time objective** | < 5 minutes (local), < 10 minutes (AWS, automatic) |
| **Data-loss risk** | Low: messages are durable in RabbitMQ; sync watermarks live in the DB |

## 1. Pre-deployment checklist (D-1)

- [ ] Change request approved; release notes shared with ERP key users & warehouse supervisor
- [ ] Unit tests green: `python -m pytest -q`
- [ ] Release tested on staging with production-like data (incl. DLQ samples)
- [ ] Mapping/config changes reviewed (e.g. `UNIT_ALIASES`)
- [ ] 3rd-party supplier (if involved) confirmed availability during the window
- [ ] Rollback version identified – local: `grep IMAGE_TAG .env`; AWS: `curl $API/health` → `version`

## 2. Deployment steps

### Local (Docker Compose)

```bash
./deploy/deploy.sh <version>                         # config changes: UNIT_ALIASES=BAO:BAG ./deploy/deploy.sh <version>
```

| # | Step | Abort / rollback condition |
|---|------|----------------------------|
| 1 | Infra pre-check (RabbitMQ, PostgreSQL healthy) | Abort, nothing changed |
| 2 | Build image `feedmill/integration:<version>` (an existing tag is reused, never rebuilt) | Abort, nothing changed |
| 3 | `pg_dump` backup → `deploy/backups/` | Abort, nothing changed |
| 4 | Replace container (queues buffer messages meanwhile) | **Auto-rollback** if the container cannot start |
| 5 | Health gate: `/health` returns 200 **and** reports the new version within 60 s | **Auto-rollback** to the previous version |

On success the running version and config are saved in `.env` (`IMAGE_TAG`, `UNIT_ALIASES`), so a later
`docker compose up -d` (e.g. after a host reboot) keeps the deployed version.

### AWS (ECS Fargate)

```bash
./deploy/aws/release.sh <version>                    # same env vars as local: UNIT_ALIASES, FAIL_HEALTHCHECK
```

| # | Step | Abort / rollback condition |
|---|------|----------------------------|
| 1 | Build arm64 image and push to ECR (immutable tags: an existing tag is reused) | Abort, nothing changed |
| 2 | Register a new task definition revision (image + config) | Abort, nothing changed |
| 3 | Rolling update: the new task starts next to the old one | – |
| 4 | ECS container health check on `/health/live` | **Circuit breaker** rolls back automatically; the old task keeps serving throughout |
| 5 | `/health` via API Gateway reports the new version; ETL task definition moves to the same image | Script exits non-zero |

## 3. Post-deployment verification (T+15 min)

| Check | Local | AWS | Expected |
|---|---|---|---|
| Health | `curl localhost:${OPS_PORT:-8080}/health` | `curl $API/health` | `status: ok`, correct version |
| Throughput | `curl localhost:${OPS_PORT:-8080}/status` | `curl $API/status` | `sales_orders` and `tickets_*` increasing |
| Backlog | RabbitMQ UI → Queues | `/status` → `queues` | `q.sales_order` and `q.weighing_ticket` near 0 |
| Errors | `docker compose logs integration --since 15m \| grep ERROR` | `aws logs tail /ecs/feedmill-demo/integration --region ap-southeast-1 --since 15m \| grep ERROR` | No new errors |
| DLQ | `/status` → `queues.*.dlq` | same, plus alarm `feedmill-demo-dead-letters` = OK | Not increasing |

## 4. Manual rollback

```bash
./deploy/deploy.sh <previous-version>                # local
./deploy/aws/release.sh <previous-version>           # AWS: reuses the image already in ECR
# Local, if the DB schema changed and is incompatible:
docker compose exec -T postgres psql -U feedmill integration < deploy/backups/pre-<version>-<ts>.sql
```

## 5. Troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| `q.sales_order.dlq` growing; log `DEAD_LETTER ... đơn vị tính 'BAO' không được hỗ trợ` (unit not supported) | Bad master data in the ERP | Fix at the source **or** add an alias (`UNIT_ALIASES`), deploy, then replay **orders first, tickets second**: `POST /admin/dlq/q.sales_order.dlq/replay`, then `.../q.weighing_ticket.dlq/replay` (header `X-Admin-Token`) |
| `q.weighing_ticket.dlq` growing; `DEAD_LETTER ... chưa được đồng bộ từ ERP` (order not synced yet) | The ticket's order is itself in the DLQ | Resolve the order first (row above), then replay the ticket DLQ |
| Log `chưa được đồng bộ từ ERP → retry n/5` | Ticket arrived before its order (normal race) | None if it resolves within 5 retries; otherwise check the ERP poller |
| `poll_failures_total{source="erp"}` rising | ERP down / returning 503 | Check ERP status; watermark guarantees catch-up, no data loss |
| Log `SOAP Fault soap:Client` from the weighbridge | Our request is rejected (bad release or config) | Not retried on purpose. Roll back the last release; contact the weighbridge supplier if unchanged on our side |
| Log `Self-check không đạt` and `/health` 503 after deploy | Invalid config in the new release (e.g. alias to an unknown unit) | Rollback already happened automatically; fix the config and redeploy |
| Many `DEVIATION` tickets | Scale calibration issue or short loading | Notify the warehouse supervisor; check scale calibration logs |
| `/health` → `rabbitmq: fail` | Broker down | Local: `docker compose restart rabbitmq`. AWS: SSM session to the host, `docker restart rabbitmq`. Pollers/consumer reconnect automatically |
| Rollback failed | Infra issue | Escalate: Integration lead → IT Infra on-call; restore from backup |

## 6. Communication templates

**Before:**
> [Planned] Integration Service v{X} will be deployed on {date} {time} (approx. 10 min). ERP and the weighbridge keep working normally; data sync may be delayed by up to 5 minutes. Contact: {name}.

**After (success):**
> [Done] v{X} deployed at {time}. Health checks passed, no backlog. Changes: {release notes}.

**After (rollback):**
> [Rolled back] v{X} did not pass health checks and was automatically rolled back to v{Y} at {time}. No data impact. Root-cause analysis in progress, ETA {time}.
