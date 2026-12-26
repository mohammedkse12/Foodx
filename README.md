# FoodX

FoodX is a wholesale food marketplace connecting merchants with factories,
built with a Flask JSON API and a React single-page application.

## Project structure

```text
foodx/
|-- backend/                   # Flask JSON API (deployed independently)
|   |-- app/                   # Flask application package
|   |   |-- __init__.py        # Application factory
|   |   |-- config.py          # Environment-based configuration
|   |   |-- database.py        # Schema initialization and migrations
|   |   |-- extensions.py      # SQLAlchemy and JWT extensions
|   |   |-- models.py          # ORM models
|   |   |-- routes/            # API controllers / blueprints (HTTP only)
|   |   |-- services/          # Business logic (authentication, OTP email)
|   |   |-- repositories/      # Data-access layer (SQL persistence)
|   |   |-- templates/spa.html # React shell served under /app/
|   |   `-- static/react/      # Built React assets only (ignored; media lives in DB)
|   |-- database/schema.sql    # PostgreSQL bootstrap schema
|   |-- database/seed/images/  # Source images imported into DB blobs by the seed script
|   |-- scripts/seed_demo.py   # Idempotent demo data seed
|   |-- tests/                 # Pytest unit and integration tests
|   |-- run.py                 # Local Flask entry point
|   `-- requirements.txt
|-- frontend/                  # React + Vite SPA (built into backend/app/static/react)
`-- .env                       # Local environment (not committed)
```

Docker tooling is intentionally kept **outside** the application repository in
the sibling folder `../foodx-docker/` (deployment configuration only).

## API endpoints

All application data is served from PostgreSQL (or the SQLite fallback when
`USE_POSTGRES=0`) through JSON endpoints under `/api/`. The legacy endpoints
`/api/login`, `/api/refresh`, and `/api/me` were removed; the React client uses
`/api/auth/*` (including `GET /api/auth/me`), `/api/catalog`, `/api/products*`,
`/api/orders`, `/api/wallet*`, `/api/debts*`, `/api/factory/*`, and
`/api/admin/*`. See `frontend/README.md` for the full request/response table.

## Wallets, escrow and money requests

Every non-Admin account (merchant or Manufacturer) owns exactly one wallet row;
Admin accounts never have a wallet. This is enforced by migration `v9` and by
database triggers on `users` and `wallets` (with the same backfill and triggers
in SQLite mode), and new accounts receive a wallet during signup.

A wallet has two balances:

- `balance` — available money that can be spent or withdrawn.
- `frozen_balance` — money held in escrow until a condition is met.

The complete money flow is:

1. **Merchant top-up:** `POST /api/wallet/topups` creates a `pending` request
   with an uploaded receipt. An Admin lists requests with
   `GET /api/admin/topups` (optional `?status=pending|approved|rejected`) and
   reviews one with `POST /api/admin/topups/<id>/review`:
   - **Approve** (`{ "decision": "approve", "reason": "..." }`): credits the
     merchant's available `balance` and records a completed `Deposit`
     transaction with `payment_method=topup`.
   - **Reject** (`{ "decision": "reject", "reason": "..." }`): the reason is
     required; no money is credited.
   - Reviewed requests cannot be reviewed again (`ALREADY_REVIEWED`).
2. **Order payment and escrow:** when a merchant creates an order
   (`POST /api/orders`), the paid deposit/full amount is deducted from the
   merchant's available `balance` and credited to each manufacturer's
   **`frozen_balance`**, not its available balance. Deferred orders hold the
   paid share in escrow and create debts for the remainder. Paying a debt
   before delivery adds that money to the manufacturer's frozen balance and
   the order's `held_amount`; paying after delivery credits available balance.
3. **Delivery acceptance:** the merchant confirms receipt with
   `POST /api/orders/<id>/accept-delivery` (alias `/accept`). The order's
   `held_amount` moves atomically from the manufacturer's `frozen_balance` to
   its available `balance`; the order becomes `completed` and records
   `delivered_at`. Only the owning merchant can accept an order, and repeated
   acceptance returns `ALREADY_DELIVERED`.
4. **Manufacturer withdrawal:** `POST /api/factory/withdrawals` creates a
   `pending` request that reserves—but does not deduct—the amount against the
   factory's available `balance` (after subtracting pending requests). Frozen
   escrow funds cannot be withdrawn. An Admin lists requests with
   `GET /api/admin/withdrawals` (optional `?status=pending|approved|rejected`)
   and reviews one with `POST /api/admin/withdrawals/<id>/review`:
   - **Approve** (`{ "decision": "approve", "reason": "..." }`): deducts the
     amount from available `balance` and records the bank payout as a completed
     `Withdrawal` transaction with `payment_method=bank_withdrawal`.
   - **Reject** (`{ "decision": "reject", "reason": "..." }`): the reason is
     required and the reserved amount becomes available again.

## Database-backed media and platform data

All business data and media live in the database; there is no static upload
directory or mock-data mode:

- Product images and top-up transfer receipts are stored as database blobs
  (`product_images.image_data`, `topup_requests.receipt_data`, plus MIME type,
  file name and size metadata).
- The FoodX logo is stored in `site_assets` and served from
  `GET /api/site-assets/logo`. Product images are served from
  `GET /api/product-images/<image_id>`. Receipts are served from the
  authenticated `GET /api/receipts/<topup_id>` endpoint (owner or Admin only).
- Uploads are validated by extension, declared MIME type and file signature
  (magic bytes) with a 2MB limit. Product images accept JPG, PNG and WEBP;
  receipts also accept PDF.
- The platform bank account is a row in `bank_accounts`, not hard-coded
  settings. Bank environment variables are only bootstrap defaults used when
  creating a brand-new database.
- `backend/scripts/seed_demo.py` reads the source images in `backend/database/seed/images/` and
  inserts them directly into the database; they are never copied to static
  storage.

## Run with Docker

Requirements: Docker Engine / Docker Desktop with Compose v2.

From the Docker folder next to the repository:

```bash
cd ../foodx-docker
docker compose --env-file ../foodx/.env up --build -d
```

If you do not have a `.env` file, run `docker compose up --build -d`; Compose
uses safe defaults. Open <http://localhost:5000> (redirects to `/app/`). The
health endpoint is at <http://localhost:5000/health>. The Docker build compiles
the React frontend automatically.

Useful commands (run from `foodx-docker`):

```bash
docker compose ps                 # service status and health
docker compose logs -f app        # application logs (OTP codes appear here)
docker compose down               # stop containers, keep the database
docker compose down -v            # stop and delete the database volume
```

### First startup

On the very first start the PostgreSQL container:

1. creates the `foodx_db` database,
2. applies `../foodx/backend/database/schema.sql` (tables include the media blob and
   branding columns),
When the app container starts it then applies any pending schema migrations,
ensures the `bank_accounts` row exists, stores the default logo from
`../foodx/backend/database/seed/images/foodx-logo.jpg` in `site_assets` if missing, and
backfills any legacy `/static/uploads/...` media referenced by older rows into
database blobs. To load the built-in demo catalog into a running container:

```bash
docker compose exec app python scripts/seed_demo.py
```

The demo catalog is only inserted when the database has no manufacturers or
products; categories, the logo asset, the bank row and an Admin account are
ensured idempotently.

Schema initialization runs only once, when the `pgdata` volume is created. To
start over and re-run initialization:

```bash
docker compose down -v
docker compose --env-file ../foodx/.env up --build -d
```

### Configuration

Shared application settings come from the repository `.env` through
`--env-file`. Compose-specific variables:

| Variable | Default in Compose | Purpose |
| --- | --- | --- |
| `DB_PASSWORD` | `foodx_pass` | Password used by both PostgreSQL and the app. It is applied only when the volume is first created. |
| `APP_PORT` | `5000` | Host port for the application. |
| `SECRET_KEY` | required, 32+ random chars | Flask session signing key. The app refuses to start outside tests with a missing or placeholder key. |
| `JWT_SECRET_KEY` | derived from `SECRET_KEY` | Optional separate JWT signing key. |
| `MAIL_*` | empty | SMTP settings for OTP email. If empty, OTP delivery is skipped unless `ALLOW_CONSOLE_OTP=1` or `OTP_FAKE_MODE=1` (local demo only). |
| `OTP_FAKE_MODE` | `0` | Local demo only: skips SMTP and returns the OTP to the React UI. Never enable in production. |
| `SESSION_COOKIE_SECURE` / `JWT_COOKIE_SECURE` | `0` | Set both to `1` when serving the app over HTTPS. |
| `TRUSTED_PROXY_HOPS` | `0` | Set to the number of trusted reverse proxies before honouring `X-Forwarded-*`; leave `0` for direct connections. |
| `ENABLE_HSTS` | `0` | Set to `1` when served over HTTPS to send HSTS. |
| `CORS_ORIGINS` | empty | Explicit comma-separated origins allowed to call `/api/*`; leave empty for the same-origin SPA. |

`DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, and `USE_POSTGRES` are set by
Compose for the application and do not need to be changed in `.env`.

Example for a different host port:

```powershell
$env:APP_PORT=8080; docker compose up -d
```

### Single-container SQLite mode

The same image can run without PostgreSQL. From the repository root:

```bash
docker build -f ../foodx-docker/Dockerfile -t foodx-app .
docker run --rm -p 5001:5000 -v foodx_instance:/app/backend/instance foodx-app
```

This starts an empty SQLite database at `/app/backend/instance/foodx.db`. The named
volume keeps data between runs. Remove it with `docker volume rm foodx_instance`.

To use an existing SQLite file from the host instead:

```bash
docker run --rm -p 5001:5000 -v "${PWD}/backend/instance:/app/backend/instance" foodx-app
```

## Run locally without Docker

Build the React frontend first (its output goes to `backend/app/static/react`):

```bash
cd frontend
npm ci
npm run build
cd ..
```

Then install the Python packages and start Flask:

```bash
pip install -r backend/requirements.txt
python backend/run.py
```

Open <http://localhost:5000/app/>. By default `USE_POSTGRES=0` and the app
uses SQLite in `backend/instance/foodx.db`. A `.env` file still needs a strong
`SECRET_KEY` (32+ random characters; see `.env.example`). For local demos
without an SMTP server, set `OTP_FAKE_MODE=1` in `.env`: the OTP is then shown
on the verification screen instead of being e-mailed.

Demo OTP mode is for local development only. Before production, set
`OTP_FAKE_MODE=0`, `ALLOW_CONSOLE_OTP=0`, configure real `MAIL_*` SMTP
credentials, and follow the [Security](#security) checklist.

To populate the empty business tables with the platform categories and a small
demo catalog (four factories, twelve products, and a funded demo merchant), run:

```bash
python backend/scripts/seed_demo.py
```

The script is idempotent: categories, the database logo asset, the platform
bank row and an Admin account are always ensured, while the demo catalog,
images and demo accounts are only created when no manufacturers or products
exist. Demo images are read from `backend/database/seed/images/` and stored as database
blobs; no files are written to `backend/app/static/uploads/`. Demo password for all
seeded accounts: `Demo@12345`.

| Account | Role | Notes |
| --- | --- | --- |
| `demo_admin` | Admin | reviews merchant top-ups and factory withdrawal requests; no wallet |
| `demo_merchant` | merchant | wallet balance 250,000 SDG |
| `demo_factory_nile` | factory | Nile factory, wallet 0 SDG |
| `demo_factory_jazira` | factory | Jazira factory, wallet 0 SDG |
| `demo_factory_amal` | factory | Amal food factory, wallet 0 SDG |
| `demo_factory_dal` | factory | Dal food company, wallet 0 SDG |

### VS Code

`.vscode/launch.json` has a ready-to-run **FoodX: Flask (run.py)** configuration
that uses the system Python interpreter and runs the **FoodX: Install all
requirements** task (installs Python packages and builds the frontend) before
starting on port 5000. Open Run and Debug, choose it, and press F5.

For frontend development with hot reload, run `npm run dev` inside `frontend/`
and open <http://localhost:5173/app/> (API calls are proxied to Flask on port
5000).

## Security

FoodX applies OWASP Top 10-oriented controls while keeping the SPA/API product
behaviour unchanged:

- **Authentication and sessions:** passwords use Werkzeug PBKDF2 hashes; login
  is rate-limited with a shared database-backed lockout keyed by account and
  client IP (so it holds across workers/restarts without locking other accounts
  behind the same IP), and ignores spoofed `X-Forwarded-For` unless
  `TRUSTED_PROXY_HOPS` is configured; OTP comparison is constant-time; pending
  signup/login data (OTP, password hash) is stored in the `server_sessions`
  database table, while the browser only holds a signed opaque session id.
  Session ids rotate/destroy pending state on successful verification.
- **JWT and CSRF:** access tokens live in `HttpOnly`, `SameSite=Lax` cookies
  (or Bearer headers); cookie-authenticated state-changing requests require the
  `X-CSRF-TOKEN` header; logout revokes the token `jti` in `revoked_tokens`.
- **Authorization:** every API route checks authentication and role
  (`Admin`, `Manufacturer`, `merchant`) and ownership on top of PostgreSQL
  constraints; Admin accounts never have wallets.
- **Input and uploads:** all SQL uses bound parameters; uploads are limited to
  2 MB and validated by extension, declared type, and magic bytes before
  storage in the database; filenames and media `Content-Type` values are
  sanitized against an allowlist; legacy URLs reject `javascript:`/`data:` and
  protocol-relative redirects.
- **Headers and browser isolation:** responses send `X-Content-Type-Options:
  nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`,
  `Permissions-Policy`, COOP/CORP, and a restrictive Content-Security-Policy
  on HTML; API responses use `Cache-Control: no-store`; CORS is disabled unless
  explicit origins are configured (wildcards are rejected); `/api/*` errors
  return generic JSON without stack traces.
- **Secret handling:** non-testing startup refuses weak/missing `SECRET_KEY`;
  JWT signing uses a derived or separate `JWT_SECRET_KEY`; SMTP uses
  certificate-verified TLS and never logs OTP codes.

### Local demo OTP

With `OTP_FAKE_MODE=1` in the local `.env`, login and signup skip SMTP and
return the generated code as `demo_code`, which the React verification screen
displays. This is **only** for local demos: production must set
`OTP_FAKE_MODE=0`, configure `MAIL_*`, and should also set
`ALLOW_CONSOLE_OTP=0` (the default). If you prefer console-only OTP for local
debugging instead of UI display, set `OTP_FAKE_MODE=0` and
`ALLOW_CONSOLE_OTP=1`; the code is printed only when SMTP is not configured.

### Production checklist

1. Use HTTPS and set `SESSION_COOKIE_SECURE=1`, `JWT_COOKIE_SECURE=1`, and
   `ENABLE_HSTS=1` (only when TLS terminates before/at Flask's trusted proxy).
2. Set a unique 32+ character `SECRET_KEY` and ideally a separate
   `JWT_SECRET_KEY`; set `DEBUG=0`.
3. Configure real SMTP (`MAIL_SERVER`, `MAIL_USERNAME`, `MAIL_PASSWORD`,
   `MAIL_DEFAULT_SENDER`) and keep `OTP_FAKE_MODE=0`,
   `ALLOW_CONSOLE_OTP=0`.
4. Leave `CORS_ORIGINS` empty for same-origin deployment, or list explicit
   origins; leave `TRUSTED_PROXY_HOPS=0` unless behind a known reverse proxy,
   then set it to the exact proxy hop count.
5. Ensure the app's database user can run migrations: on startup `v10` creates
   `server_sessions` and `revoked_tokens` (also included in
   `backend/database/schema.sql`). Existing `v8`–`v12` migrations run
   automatically too (`v12` adds order escrow tracking columns `held_amount`
   and `delivered_at`).
6. Run dependency checks when updating packages:
   `python -m pip install pip-audit && python -m pip_audit -r backend/requirements.txt`
   and `npm audit` inside `frontend/`.
7. Run the test suite (`python -m pytest`) after configuration changes.

## Tests

The test suite uses `pytest` and runs against an isolated temporary SQLite
database per test; it never connects to the live PostgreSQL database
(`foodx_db`). No Docker, SMTP server, or `.env` file is required.

```bash
# Run everything (unit + integration)
python -m pytest

# Run only one layer
python -m pytest backend/tests/unit
python -m pytest backend/tests/integration
```

- `backend/tests/unit/` covers API helpers, money/integer/boolean parsing, upload
  validation, auth/OTP helpers, wallet/order/transaction serializers, pricing
  allocation, mailer fallback/SMTP handling, database schema/media backfill and
  wallet triggers, models, and Admin serializers.
- `backend/tests/integration/` covers authentication and OTP flows (signup, login,
  lockout, logout, tokens), catalog/categories/DB media, factory product CRUD
  and uploads, merchant wallets/top-ups/receipts/debts/orders, Admin top-up
  approval/rejection, order escrow and delivery acceptance, factory
  withdrawals and Admin approval/rejection, SPA deep links, legacy 404 routes,
  and API error handling.

## Troubleshooting

- **Port already in use** — start with another host port: `APP_PORT=8080 docker compose up -d`.
- **Database password changed** — the password is baked into the existing
  volume. Reset with `docker compose down -v` or update it inside PostgreSQL.
- **Schema or seed changed but the database is unchanged** — initialization
  runs only on an empty volume. Run `docker compose down -v` and start again.
- **Login/signup OTP not received** — for local demos set `OTP_FAKE_MODE=1` in
  `.env` and restart; the code appears on the verification screen. For real
  e-mail configure `MAIL_*` SMTP settings; otherwise `ALLOW_CONSOLE_OTP=1`
  prints the code to the server console (local only). Check
  `docker compose logs -f app`.
- **View the tables** — `docker compose exec db psql -U mohammed -d foodx_db -c '\dt'`.
