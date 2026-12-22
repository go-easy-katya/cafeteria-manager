# Deploying to PythonAnywhere

Safe update procedure for the live-cleanup branch. Do not skip the backup.

## 1. Back up the database

On PythonAnywhere, in the web app's directory:

```bash
cp instance/cafe.db instance/cafe.db.backup-$(date +%Y%m%d-%H%M%S)
```

Keep that backup until the new version has been checked (step 6).

## 2. Set environment variables

In the web app's environment settings (or the project's `.env` on the
server — never commit it):

- `SECRET_KEY` — a long random value.
- `ADMIN_USERNAME` / `ADMIN_PASSWORD_HASH` — the admin account.
- `WORKER_USERNAME` / `WORKER_PASSWORD_HASH` — the worker account. Set both
  to enable it (use a new private password, stored only as its hash);
  leave both unset to disable it.
- `DEMO_USERNAME` / `DEMO_PASSWORD_HASH` — the read-only demo account
  (username `demo`; see README).
- Optional: `DATABASE_URL`, `APP_TIMEZONE` (default `Europe/Moscow`).

Generate a password hash with:

```bash
python -c "from werkzeug.security import generate_password_hash; print(generate_password_hash('PUT-PASSWORD-HERE'))"
```

## 3. Update the code

Fetch the `live-cleanup` branch and check it out (or upload the files),
then install dependencies in the app's virtualenv:

```bash
pip install -r requirements.txt
```

Requires Python 3.10.

## 4. Run the database migration

```bash
python migrate_menu_item_names.py
```

This adds the name-snapshot columns to `menu_item`, fills them from the
existing dishes, and leaves a timestamped backup next to the database.
It is safe to run more than once. Existing rows are never deleted.

## 5. Reload and check

Reload the web app, then verify:

- the admin login works and the dashboard opens;
- the demo login (`demo`) works and its write attempts are rejected;
- the menu editor, bakery page and both print pages render;
- yesterday's menu printout still shows the original dish names.

## 6. Roll back (if anything is wrong)

1. Stop / reload is not enough — restore the code version that was running
   before the update.
2. Restore the database backup from step 1:

   ```bash
   cp instance/cafe.db.backup-<timestamp> instance/cafe.db
   ```

3. Reload the web app and check the old version serves normally again.
4. Keep the failed version's files and the restored backup for diagnosis;
   delete the `live-cleanup` checkout only once the cause is understood.
