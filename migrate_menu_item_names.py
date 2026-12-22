"""Add name snapshots to menu_item and fill them from dish.

Uses the same database file as app.py: loads .env next to this script and
resolves a relative SQLite path against the instance folder, exactly like
Flask-SQLAlchemy does. Refuses to run if the database file does not exist.
Backs the database up (timestamped copy beside the original) before any
change. Safe to run more than once.

Run from the project root:  python migrate_menu_item_names.py
"""
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent


def resolve_db_path():
    load_dotenv(BASE_DIR / '.env')
    url = os.environ.get('DATABASE_URL') or 'sqlite:///cafe.db'
    if url in ('sqlite://', 'sqlite:///:memory:'):
        raise SystemExit("DATABASE_URL points to an in-memory database; nothing to migrate.")
    if not url.startswith('sqlite:///'):
        raise SystemExit(f"Only SQLite DATABASE_URL values are supported, got: {url!r}")
    raw = url[len('sqlite:///'):].split('?', 1)[0]
    path = Path(raw)
    if not path.is_absolute():
        path = BASE_DIR / 'instance' / path
    return path


def make_backup(db_path):
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    backup = db_path.with_name(f"{db_path.name}.backup-{stamp}")
    counter = 1
    while backup.exists():
        counter += 1
        backup = db_path.with_name(f"{db_path.name}.backup-{stamp}-{counter}")
    shutil.copy2(db_path, backup)
    return backup


def migrate(db_path=None):
    db_path = Path(db_path) if db_path is not None else resolve_db_path()
    if not db_path.is_file():
        raise SystemExit(f"Database file does not exist: {db_path} (refusing to create one)")
    backup = make_backup(db_path)
    conn = sqlite3.connect(db_path)
    try:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(menu_item)")]
        if not columns:
            raise SystemExit(f"No menu_item table in {db_path}; backup left at {backup}")
        with conn:
            if 'name_ru' not in columns:
                conn.execute("ALTER TABLE menu_item ADD COLUMN name_ru VARCHAR(100)")
            if 'name_en' not in columns:
                conn.execute("ALTER TABLE menu_item ADD COLUMN name_en VARCHAR(100)")
            cur = conn.execute(
                "UPDATE menu_item SET name_ru = "
                "(SELECT name_ru FROM dish WHERE dish.id = menu_item.dish_id) "
                "WHERE name_ru IS NULL"
            )
            filled_ru = cur.rowcount
            cur = conn.execute(
                "UPDATE menu_item SET name_en = "
                "(SELECT name_en FROM dish WHERE dish.id = menu_item.dish_id) "
                "WHERE name_en IS NULL"
            )
            filled_en = cur.rowcount
    finally:
        conn.close()
    print(f"Backup: {backup}")
    print(f"Filled name_ru on {filled_ru} row(s), name_en on {filled_en} row(s).")
    print("Migration complete.")
    return backup


if __name__ == '__main__':
    migrate()
