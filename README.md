# bokför

A small, self-hosted bookkeeping application for Swedish sole traders and micro companies.
Double-entry verifications against a chart of accounts, VAT handled per row, immutable
verifications with annulment instead of deletion, and reports.

This is a working application, not a SaaS skeleton: it ran as a real service with real
bookkeeping operations in it, and the code is what was left after the parts that could not be
published were removed.

## What this fork does not contain

Two things were stripped from the internal version, both deliberately:

- **The rule base.** The internal copy carries a knowledge base of bookkeeping rules extracted
  page by page from a copyrighted Swedish accounting textbook (chapter, page number, worked
  example). Those files are not open source, so they are not here. The application does not
  depend on them at runtime; they were a planned "smart posting" source, and the posting logic
  that ships here works from history and account-name matching only.
- **Internal business documents.** Strategy notes, market analysis, penetration test reports and
  board minutes from the original project are private and stay private.

## What it does

- Register a company, book verifications with date, text and rows (account, debit or credit).
- VAT per row: tick *Inkl.* and the row is split into net plus VAT on the standard BAS accounts.
- A verification must balance before it can be saved; there is no way to save an unbalanced one.
- Booked verifications can never be edited or deleted. A mistake is annulled, which creates a
  counter-verification, and the trail is kept. That is a legal requirement in Sweden, not a
  preference.
- Reports: result and balance, VAT report, key figures, plus SIE4 and CSV export paths.
- Import of bank statement rows and a guided posting mode.

## Stack

Python 3.12+, FastAPI, Jinja2 with HTMX (no JavaScript framework, no CDN, so the content security
policy stays at `script-src 'self'`), SQLite through SQLAlchemy 2.0, bcrypt password hashing,
signed session cookies and CSRF tokens on every form.

## Run

```
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
python scripts/seed_kontoplan.py --db sqlite:///./bokfor_dev.db
uvicorn app.main:app --reload --port 8400
```

Configuration by environment: `BOKFOR_ENV` (dev or prod), `BOKFOR_DATABASE_URL`,
`BOKFOR_SECRET_KEY`.

## Tests

```
pytest          # about 630 tests, under two minutes
```

## On the chart of accounts

`seed/kontoplan.json` is a subset of the BAS chart of accounts, which is the standard Swedish
numbering scheme. BAS is published by BAS-kontogruppen and its status as a compilation is their
call, not ours. If you need a different or extended chart, replace that file, or seed your own:
nothing in the application hard-codes account numbers beyond the VAT accounts the split uses.

## Licence

MIT, see LICENSE.
