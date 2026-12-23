# IPO Platform

A Django REST API for Indian IPOs: listings, investor bids, live subscription status and allotment processing.

## Quick start

```bash
uv venv .venv -p 3.13            # or: python3 -m venv .venv
uv pip install -p .venv/bin/python -r requirements.txt
.venv/bin/python manage.py migrate
.venv/bin/python manage.py seed_data --clear      # 40 IPOs, 20K investors, 50K bids
.venv/bin/python manage.py createsuperuser
.venv/bin/python manage.py runserver
```

Open http://localhost:8000/api/ for the browsable API and http://localhost:8000/admin/ for the admin.

## Features

- **IPO listing** with filtering by status, exchange, sector and date range, plus search and ordering.
- **Subscription tracking**: investors place and withdraw bids; category-wise demand vs. reserved shares is computed live.
- **Allotment processing**: lottery for oversubscribed Retail/HNI, proportional for QIB, refunds for unallotted money and for bids below the final issue price. Runs under a row lock and is reproducible with a seed.
- **Public allotment check** by PAN, like a registrar's website.

## API

All responses use one envelope:

```json
{"success": true, "data": ..., "meta": {"pagination": {...}}}
{"success": false, "error": {"code": "bid_outside_price_band", "message": "...", "details": {"bid_price": ["..."]}}}
```

| Method | Path | Who | Purpose |
|---|---|---|---|
| GET | `/api/health/` | anyone | Liveness + DB check for uptime monitors |
| GET | `/api/ipos/` | anyone | List IPOs. `?status=OPEN&sector=Fintech&search=tech&ordering=-open_date&page=2&page_size=50` |
| POST, PATCH | `/api/ipos/`, `/api/ipos/{id}/` | staff | Create / edit an IPO |
| GET | `/api/ipos/{id}/subscription-status/` | anyone | Times subscribed per category |
| POST | `/api/ipos/{id}/allot/` | staff | Run allotment. Body: `{"seed": 42, "final_issue_price": "205.00"}` (both optional) |
| GET | `/api/ipos/{id}/allotment-status/?pan=ABCDE1234F` | anyone | Allotment result for one PAN |
| GET, POST | `/api/investors/me/` | user | View / create own investor profile |
| GET, POST | `/api/investors/` | staff | Manage all investors |
| GET, POST | `/api/subscriptions/` | user | Own bids (staff: all). Cursor-paginated. `?ipo=1&status=PENDING` |
| POST | `/api/subscriptions/{id}/withdraw/` | owner | Withdraw a pending bid while the IPO is open |

Example bid:

```bash
curl -u alice:password -X POST localhost:8000/api/subscriptions/ \
  -H 'Content-Type: application/json' -d '{"ipo": 12, "lots": 2, "bid_price": "1046"}'
```

### Bid validation rules

- IPO must be `OPEN` and today must be inside its bidding window.
- Bid price must be within the price band.
- Retail applications are capped at ₹2,00,000. HNI applications must exceed it.
- No bid can exceed the shares reserved for the investor's category.
- One active bid per investor per IPO (enforced by a partial unique constraint; duplicates return 409).

## Performance

- **Indexes** on `(status, -open_date)` for the listing query, `(ipo, category, status)` for allotment and subscription-status aggregation, and `(investor, -created_at)` for "my bids".
- **No N+1 queries**: IPO totals come from `annotate()` in the page query; subscriptions use `select_related("ipo", "investor")`. Tests assert query counts stay constant as data grows.
- **Cursor pagination** on subscriptions avoids `COUNT(*)` and deep `OFFSET` scans.
- `allotment` reads only needed columns and writes with batched `bulk_update`.
- Every response carries an `X-Response-Time-Ms` header; requests slower than `SLOW_REQUEST_MS` are logged.

Measure it yourself after seeding:

```bash
.venv/bin/python manage.py benchmark_api --iterations 100
```

## Operations

- `python manage.py sync_ipo_status` opens and closes IPOs by date. Schedule it daily, e.g. with cron.
- Set `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST` to use PostgreSQL (install `psycopg[binary]`). SQLite is the default.
- Production settings: `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=0`, `DJANGO_ALLOWED_HOSTS`.

## Tests

```bash
.venv/bin/python manage.py test ipo
```

## Simplifications

- Unsubscribed quota in one category is not spilled over to others.
- No payment, UPI mandate or demat integration; `amount` and `refund_amount` are bookkeeping only.
- Throttling uses the local-memory cache; use Redis in a multi-process deployment.
