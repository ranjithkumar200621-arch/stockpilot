# Stockpilot

A working inventory and sales dashboard for a small shop. Add and edit products, set reorder levels, record sales, restock or adjust inventory with a reason, inspect stock movement, review revenue and gross profit, and export sales to CSV.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
flask --app app run
```

Open http://127.0.0.1:5000. The SQLite database is created automatically. Set `DATABASE` to change its location. Set `CURRENCY_SYMBOL` to display another currency symbol, for example `₹`. Start by adding a product, then record a sale and review the dashboard.

## Design decisions

Money is stored as integer cents to avoid floating point errors. Sale and stock changes share one transaction, and the stock update checks available quantity in its SQL condition. Each sale stores the unit price and cost at the time of purchase, so later product edits cannot rewrite historical profit. Stock movements record restocks, sales, and manual corrections with a reason. Reports aggregate recorded sales and CSV export provides raw sale data.

This is a single workspace local demo. For a shared internet deployment, add account access control, set a durable `SECRET_KEY`, use HTTPS, and configure a production WSGI server.

## Tests

```bash
pip install pytest
pytest -q
```

The tests cover adding a product, a successful sale, insufficient stock, restocking, reporting, export, invalid amounts, and CSRF protection.
