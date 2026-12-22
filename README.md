# Banana Leaf Cafeteria Manager

Flask app for the Banana Leaf cafeteria: daily menus (with search,
collapsible categories, selected count, sticky Save and copy-previous-menu),
complex lunch, checklist, notes, bakery inventory (stats and CSV export),
supplies and reminders, with a dark/light theme and printable menu pages.
Saved menus keep name snapshots, so renaming a dish does not rewrite
already-printed history; today's date follows the configured time zone
(`Europe/Moscow` by default).

## Demo login

A public read-only demo account is available:

- Username: `demo`
- Password: `guestpass`

The demo account can view every page (except the bakery CSV exports and the
checklist template editor, which are blocked), but the server rejects all of
its write requests and no Save/Add/Delete controls are shown.

## Configuration

Accounts and the secret key come from environment variables (see
`.env.example`); passwords are stored only as hashes. Never commit `.env`.

- `SECRET_KEY` — required; the app refuses to start without it.
- `ADMIN_USERNAME` / `ADMIN_PASSWORD_HASH` — admin account.
- `WORKER_USERNAME` / `WORKER_PASSWORD_HASH` — optional worker account;
  set both to enable it, leave both unset to disable it.
- `DEMO_USERNAME` / `DEMO_PASSWORD_HASH` — demo account (see above).
- `DATABASE_URL` — optional; defaults to the SQLite file `cafe.db` in the
  `instance/` folder.
- `APP_TIMEZONE` — optional; defaults to `Europe/Moscow`.

## Setup

1. Install dependencies: `pip install -r requirements.txt`
2. Set the environment variables above (in `.env` or the host's environment).
3. If you are reusing an older database, run
   `python migrate_menu_item_names.py` once (it backs the database up first).
4. Run: `python app.py`
