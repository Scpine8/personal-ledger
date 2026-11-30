# Personal Ledger

A personal finance service. It connects bank and brokerage accounts through [Plaid](https://plaid.com), stores balances, transactions, and investments in Postgres, and exposes a query API any client can call.

A local page at `/` opens Plaid Link and lists connected accounts. The contract for other clients is still JSON over HTTP. FastAPI’s `/docs` inspects that contract.

## Architecture

```
  any client (curl, script, future UI)
                 |
                 |  X-API-Key (15-minute session)
                 v
          ┌──────────────┐
          │  HTTP /v1    │  connect · sync · query · webhooks
          └──────┬───────┘
                 v
          ┌──────────────┐
          │   services   │  provider-agnostic use cases
          └──────┬───────┘
                 │
        ┌────────┴─────────┐
        v                  v
 ┌─────────────┐    ┌─────────────┐
 │  provider   │    │  Postgres   │
 │ plaid|mock  │    │    Neon     │
 └─────────────┘    └─────────────┘
```

Layers:

| Layer | Responsibility |
| --- | --- |
| `api/` | HTTP only. Auth, status codes, JSON shapes. |
| `services/` | Connect, incremental sync, filtered queries, net-worth summary. |
| `providers/` | Talk to Plaid (or a deterministic mock). Normalized DTOs, no SQL. |
| `db/` | SQLAlchemy models on Postgres, indexes for date/account/merchant lookups. |

Internal IDs are UUIDs. Plaid IDs are stored as `provider_*` columns so a second source could be added without rewriting the query API. Access tokens never appear in responses.

### Postgres

`DATABASE_URL` is a Postgres connection string. Local and deployed runs use the Neon database. The server refuses to start on any other engine. Indexes cover the date, account, and merchant lookups the query API runs.

### Plaid products

On connect, the service requests **Transactions** and **Investments**:

- Cash/credit activity is pulled with `/transactions/sync` and applied as added / modified / removed using a stored cursor.
- Positions come from `/investments/holdings/get` (snapshot replace per item).
- Brokerage activity comes from `/investments/transactions/get` (upsert, last ~24 months).
- Current balances come from `/accounts/balance/get` and are also appended to `balance_snapshots`.

A live Plaid client completes Link in *its* UI, then posts the `public_token` here. This service never renders Link.

Without `PLAID_CLIENT_ID` / `PLAID_SECRET`, the mock provider attaches a sample checking, credit, and brokerage item so the query API is usable immediately.

## Data model

- `items` — linked institution + cursor + encrypted-at-rest-by-filesystem access token
- `accounts` — current balances, type, mask
- `balance_snapshots` — history taken on every sync
- `transactions` — Plaid Transactions (positive amount = money leaving the account)
- `securities` / `holdings` — investment lots
- `investment_transactions` — buys, sells, dividends (Plaid investments sign convention)

Indexed for the queries this API actually runs: `(account_id, posted_on)`, `posted_on`, `merchant_name`, `category_primary`, holdings by account.

## HTTP API

`/health` and `POST /v1/session` are open. `POST /v1/webhooks/plaid` uses `X-Webhook-Secret` and only syncs while the database is unlocked. Every other `/v1` route requires `X-API-Key` (a session token from `POST /v1/session`). That login also enables the `ledger_reader` Postgres role for 15 minutes. A static API key is not accepted.

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/session` | Exchange a current authenticator code for a 15-minute `api_key` |
| `POST` | `/v1/link/token` | Create a Plaid Link token for any client |
| `POST` | `/v1/items` | Exchange `public_token` (omit in mock mode) and run an initial sync |
| `GET` | `/v1/items` | List linked institutions |
| `POST` | `/v1/items/{id}/sync` | Pull latest balances, transactions, holdings |
| `GET` | `/v1/accounts` | Accounts + current balances |
| `GET` | `/v1/balances` | Same, filterable by account |
| `GET` | `/v1/balances/history` | Balance snapshots |
| `GET` | `/v1/transactions` | Filter by `start`, `end`, `account_id`, `q`, `pending`, `category`; paginate with `limit`/`offset` |
| `GET` | `/v1/investments/holdings` | Current lots |
| `GET` | `/v1/investments/transactions` | Brokerage activity |
| `GET` | `/v1/summary` | Cash + investments − liabilities |
| `POST` | `/v1/webhooks/plaid` | Sync on Plaid update webhooks |

Interactive schema: `http://127.0.0.1:8787/docs`

## Run locally

```bash
make setup
make serve
```

`make setup` copies `.env.example` to `.env` when that file is missing, then installs dependencies. Put Plaid keys, `LEDGER_OWNER_DATABASE_URL` (the Neon owner URL), and a generated `LEDGER_FACTOR_KEY` in `.env`. One-time setup:

```bash
uv run ledger enroll-totp
uv run ledger init-reader-role
```

Scan the printed `otpauth://` URI. `init-reader-role` creates `ledger_reader` with `NOLOGIN`. A valid authenticator code enables that role for 15 minutes; when the window ends the role cannot log in. Ledger queries (HTTP and `make`) use only `ledger_reader`, never the owner URL.

The server listens on **8787**. Open `http://127.0.0.1:8787`, enter the 6-digit code, and use **Connect institution**. The page does not load accounts until that code is accepted.

`make publish-db` creates any missing tables via the owner URL. `make` financial queries need a live unlock:

```bash
CODE=123456 make net-worth
```

Or unlock in the UI first, then run `make net-worth` without `CODE`. A Neon project owner can still open the console with the owner URL; this design stops standing reader passwords and locked-out direct SQL.

Mock mode (empty Plaid keys) attaches the sample institution from that button, or from:

```bash
curl -s http://127.0.0.1:8787/health
TOKEN=$(curl -s -X POST http://127.0.0.1:8787/v1/session \
  -H "Content-Type: application/json" -d '{"code":"123456"}' \
  | python -c 'import json,sys; print(json.load(sys.stdin)["api_key"])')
curl -s -X POST http://127.0.0.1:8787/v1/items \
  -H "X-API-Key: $TOKEN" -H "Content-Type: application/json" -d '{}'
curl -s http://127.0.0.1:8787/v1/summary -H "X-API-Key: $TOKEN"
curl -s "http://127.0.0.1:8787/v1/transactions?q=uber" -H "X-API-Key: $TOKEN"
```

Replace `123456` with the current authenticator code. The token stops working after 15 minutes.

With Plaid credentials in `.env`, **Connect institution** opens Link, exchanges the `public_token`, and runs the first sync. Later reads come from the database. Sandbox sign-in on the page is First Platypus Bank, `user_good` / `pass_good`.

## Tests

```bash
uv sync --extra dev
TEST_DATABASE_URL=postgresql://USER:PASSWORD@localhost:5432/ledger_test uv run pytest
```

`TEST_DATABASE_URL` must be a Postgres database that is not the live Neon database. The suite creates tables there and truncates them when it finishes. Without that variable, tests that talk to the database fail before opening a connection.
