# Marketplace Seller & Ads Panel (prototype)

A small self-hosted dashboard that collects and displays Ozon seller and advertising data. This snapshot also includes an optional read-only Wildberries collector. The services use Python's standard library and SQLite; the project is not affiliated with Ozon or Wildberries.

## Requirements and configuration

- Python 3.10+.
- Ozon API credentials supplied only through environment variables: `OZON_SELLER_CLIENT_ID`, `OZON_SELLER_API_KEY`, `OZON_PERF_CLIENT_ID`, and `OZON_PERF_CLIENT_SECRET`.
- Optional Wildberries read-only token: `WB_TOKEN_READ`.
- Never commit real credentials, database files, logs, or exports. Example env files contain blanks only.

For a local dashboard, use a separate development database and create the first user with a one-time setup link:

```powershell
$env:PANEL_DB = "$PWD/panel-dev.db"
$env:PORT = "8080"
$env:PANEL_BASE_URL = "http://127.0.0.1:8080"
py -3 admin.py create-setup-link
py -3 web.py
```

Open the printed URL before its 15-minute expiry and create an account with a password of at least 10 characters. The setup token is stored as a SHA-256 digest and cannot be reused after an account is created.

For remote setup behind HTTPS, set PANEL_BASE_URL to the public HTTPS origin before generating the link. The server itself remains bound to loopback.

Configure `ozon-keys.env.example` and, if needed, `wb-keys.env.example` as private environment files before starting collectors. The Linux `install.sh` script installs systemd services and requires root access; review it before use. It defaults to `/root/panel-src`, or accepts another source directory through `PANEL_SRC_DIR`.

## Recommendation settings

Open **Advertising → Recommendation settings** to adjust the thresholds used for campaign hints. Settings are stored in the selected marketplace database, so Ozon and Wildberries can use different values. The initial defaults are 2.5× average DRR and RUB 1,500 spend before a stop hint, 1.4× for a reduce hint, 0.75× plus 20 days of stock for an increase hint, 7 days of stock before suggesting waiting, and a 20% suggested increase step.

These are configurable heuristics, not universal business rules or financial advice. Review them against your margins, seasonality, inventory, and goals. The dashboard only displays suggestions; it does not change bids or budgets.

## Tests

Tests use temporary SQLite databases and do not call marketplace APIs:

```powershell
py -3 -m unittest discover -s tests -v
```

## Security and limitations

The dashboard listens on `127.0.0.1` by default. Put it behind a properly configured HTTPS reverse proxy for remote access. The setup link is a bearer credential; share it only with the intended administrator. Collectors can use live credentials, so run them only after reviewing the requested API permissions and data handling.

This is an experimental snapshot with limited tests. It needs broader API fixtures and operational documentation. A clean test run does not prove correct behavior against live APIs.

## License

Licensed under MIT.

## Roadmap

- Decide whether to keep the optional read-only WB collector or split it into a separate project.
- Add sanitized Ozon API fixtures and collector tests without real credentials.
- Cover rate limits, retries, backfill and schema migration paths.
- Document an HTTPS deployment and the one-time administrator bootstrap lifecycle.
