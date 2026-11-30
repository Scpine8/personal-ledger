# Personal Ledger

UI-agnostic FastAPI service. Python 3.12, managed with `uv`. Postgres (Neon). `LEDGER_OWNER_DATABASE_URL` (or `DATABASE_URL`) is required for schema/unlock only.

## Cursor Cloud specific instructions

- Dependencies are installed by the environment `install` script: `uv sync --frozen --extra dev`.
- Tests: `TEST_DATABASE_URL` must be a Postgres URL that is not the live Neon database, then `uv run pytest`.
- API: `uv run ledger` listens on port 8787. Open `/` and enter the authenticator code before accounts load. `/health` is open. `POST /v1/session` exchanges that code for a 15-minute token and enables `ledger_reader`. Other `/v1` routes require that token in `X-API-Key`. Enroll with `uv run ledger enroll-totp`. Create the reader role with `uv run ledger init-reader-role`.
- Make queries: `CODE=123456 make net-worth` (or unlock via the UI first).
- When `PLAID_CLIENT_ID` and `PLAID_SECRET` are unset, the service uses the built-in mock institution. Do not put live Plaid secrets in the repo. Add them as Cursor Secrets only when a task needs sandbox Plaid.
- Do not commit `.env` or database credentials.
