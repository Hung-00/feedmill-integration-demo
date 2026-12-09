# Runbook – Integration Service Deployment

| | |
|---|---|
| **Service** | `integration` (ERP ↔ Weighbridge ↔ Integration DB) |
| **Owner** | Integration & Deployment team |
| **Change window** | Weekdays 12:00–13:00 or after 18:00 (outside truck loading peaks 06:00–11:00) |
| **Rollback time objective** | < 5 minutes |
| **Data-loss risk** | Low: messages are durable in RabbitMQ; sync watermarks live in the DB |

## 1. Pre-deployment checklist (D-1)

- [ ] Change request approved; release notes shared with ERP key users & warehouse supervisor
- [ ] Unit tests green: `python -m pytest -q`
- [ ] Release tested on staging with production-like data (incl. DLQ samples)
- [ ] Mapping/config changes reviewed (e.g. `UNIT_ALIASES`)
- [ ] 3rd-party supplier (if involved) confirmed availability during the window
- [ ] Rollback version identified: `cat deploy/.current_version`

## 2. Deployment steps

```bash
./deploy/deploy.sh <version>
```

The script runs these steps automatically:

| # | Step | Abort / rollback condition |
|---|------|----------------------------|
| 1 | Infra pre-check (RabbitMQ, PostgreSQL healthy) | Abort, nothing changed |
| 2 | Build image `deheus/integration:<version>` | Abort, nothing changed |
| 3 | `pg_dump` backup → `deploy/backups/` | Abort, nothing changed |
| 4 | Replace container (queues buffer messages meanwhile) | – |
| 5 | Health gate: `/health` returns 200 **and** reports the new version within 60 s | **Auto-rollback** to the previous version |

## 3. Post-deployment verification (T+15 min)

| Check | Command | Expected |
|---|---|---|
| Health | `curl localhost:8080/health` | `status: ok`, correct version |
| Throughput | `curl localhost:8080/status` | `sales_orders` and `tickets_*` increasing |
| Backlog | RabbitMQ UI → Queues | `q.sales_order` and `q.weighing_ticket` near 0 |
| Errors | `docker compose logs integration --since 15m \| grep ERROR` | No new errors |
| DLQ | `/status` → `queues.*.dlq` | Not increasing |

## 4. Manual rollback

```bash
./deploy/deploy.sh <previous-version>
# If the DB schema changed and is incompatible:
docker compose exec -T postgres psql -U deheus integration < deploy/backups/pre-<version>-<ts>.sql
```

## 5. Troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| `q.sales_order.dlq` growing; `x-error` = *unit not supported* | Bad master data in the ERP (e.g. `BAO`) | Fix at the source **or** add an alias (`UNIT_ALIASES`), deploy, then `POST /admin/dlq/q.sales_order.dlq/replay` |
| Log shows *order not yet synced* + retries | Ticket arrived before its order (normal race) | None if it resolves within 5 retries; otherwise check the ERP poller |
| `poll_failures_total{source="erp"}` rising | ERP down / returning 503 | Check ERP status; watermark guarantees catch-up, no data loss |
| Many `DEVIATION` tickets | Scale calibration issue or short loading | Notify the warehouse supervisor; check scale calibration logs |
| `/health` → `rabbitmq: fail` | Broker down | `docker compose restart rabbitmq`; pollers/consumer reconnect automatically |
| Rollback failed | Infra issue | Escalate: Integration lead → IT Infra on-call; restore from backup |

## 6. Communication templates

**Before:**
> [Planned] Integration Service v{X} will be deployed on {date} {time} (approx. 10 min). ERP and the weighbridge keep working normally; data sync may be delayed by up to 5 minutes. Contact: {name}.

**After (success):**
> [Done] v{X} deployed at {time}. Health checks passed, no backlog. Changes: {release notes}.

**After (rollback):**
> [Rolled back] v{X} did not pass health checks and was automatically rolled back to v{Y} at {time}. No data impact. Root-cause analysis in progress, ETA {time}.
