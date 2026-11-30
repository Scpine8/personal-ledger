# Personal Ledger

UI-agnostic FastAPI service. Python 3.12, managed with `uv`. Postgres (Neon). `DATABASE_URL` is required.

## Cursor Cloud specific instructions

- Dependencies are installed by the environment `install` script: `uv sync --frozen --extra dev`.
- Tests: `TEST_DATABASE_URL` must be a Postgres URL that is not the live Neon database, then `uv run pytest`.
- API: `uv run ledger` listens on port 8787. Open `/` to connect an institution. `/health` is open. `/v1` routes require header `X-API-Key`. The default key is `dev-local-key`.
- When `PLAID_CLIENT_ID` and `PLAID_SECRET` are unset, the service uses the built-in mock institution. Do not put live Plaid secrets in the repo. Add them as Cursor Secrets only when a task needs sandbox Plaid.
- Do not commit `.env` or database credentials.
