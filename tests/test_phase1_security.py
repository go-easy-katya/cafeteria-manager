import html
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlparse

from werkzeug.security import generate_password_hash

REPO_ROOT = Path(__file__).resolve().parent.parent
_TEST_TMP_DIR = tempfile.TemporaryDirectory()

ADMIN_USERNAME = "test-admin-user"
ADMIN_PASSWORD = "-".join(["made-up", "admin", "password", "for", "tests"])
WORKER_USERNAME = "test-worker-user"
WORKER_PASSWORD = "-".join(["made-up", "worker", "password", "for", "tests"])
DEMO_USERNAME = "test-demo-user"
DEMO_PASSWORD = "-".join(["made-up", "demo", "password", "for", "tests"])

os.environ["SECRET_KEY"] = "-".join(["test-only-secret-value", "for-unit-tests"])
os.environ["ADMIN_USERNAME"] = ADMIN_USERNAME
os.environ["ADMIN_PASSWORD_HASH"] = generate_password_hash(ADMIN_PASSWORD)
os.environ["WORKER_USERNAME"] = WORKER_USERNAME
os.environ["WORKER_PASSWORD_HASH"] = generate_password_hash(WORKER_PASSWORD)
os.environ["DEMO_USERNAME"] = DEMO_USERNAME
os.environ["DEMO_PASSWORD_HASH"] = generate_password_hash(DEMO_PASSWORD)
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(
    _TEST_TMP_DIR.name, "test.db"
).replace("\\", "/")

from app import (  # noqa: E402
    app, db, BakeryItem, ChecklistItem, ComplexLunchItem, ComplexLunchMenu,
    DailyBakeryRecord, DailyChecklist, DailyMenu, Dish, MenuItem, Note,
    SupplyItem, today,
)

app.config["TESTING"] = True


def extract_csrf(response):
    match = re.search(rb'<meta name="csrf-token" content="([^"]+)"', response.data)
    if not match:
        raise AssertionError("CSRF meta token not found in response")
    return html.unescape(match.group(1).decode())


def login(client, username, password, next_url=None):
    login_url = "/login"
    if next_url is not None:
        login_url += "?next=" + next_url
    token = extract_csrf(client.get(login_url))
    data = {"csrf_token": token, "username": username, "password": password}
    if next_url is not None:
        data["next"] = next_url
    return client.post(login_url, data=data)


def logged_in_client(username, password):
    client = app.test_client()
    response = login(client, username, password)
    assert response.status_code == 302, response.status_code
    return client


def post_with_csrf(client, url, data=None, page_url="/"):
    token = extract_csrf(client.get(page_url))
    payload = dict(data or {})
    payload["csrf_token"] = token
    return client.post(url, data=payload)


def tearDownModule():
    with app.app_context():
        db.session.remove()
        db.engine.dispose()
    _TEST_TMP_DIR.cleanup()


def run_app_subprocess(env_updates, removals=()):
    env = os.environ.copy()
    for key in removals:
        env.pop(key, None)
    env.update(env_updates)
    env["PYTHONPATH"] = str(REPO_ROOT)
    return subprocess.run(
        [sys.executable, "-c", "import app; print(sorted(u.role for u in app.users_by_id.values()))"],
        capture_output=True,
        text=True,
        env=env,
        cwd=_TEST_TMP_DIR.name,
    )


class StartupTests(unittest.TestCase):
    def test_refuses_to_start_without_secret_key(self):
        result = run_app_subprocess({}, removals=("SECRET_KEY",))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing required environment variable: SECRET_KEY", result.stderr)

    def test_worker_disabled_when_worker_env_unset(self):
        result = run_app_subprocess(
            {}, removals=("WORKER_USERNAME", "WORKER_PASSWORD_HASH")
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("'admin'", result.stdout)
        self.assertIn("'demo'", result.stdout)
        self.assertNotIn("'worker'", result.stdout)

    def test_worker_env_must_be_set_as_a_pair(self):
        result = run_app_subprocess({}, removals=("WORKER_PASSWORD_HASH",))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("WORKER_USERNAME and WORKER_PASSWORD_HASH", result.stderr)


class AuthTests(unittest.TestCase):
    def test_login_requires_csrf(self):
        client = app.test_client()
        response = client.post(
            "/login",
            data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        )
        self.assertEqual(response.status_code, 400)

    def test_admin_login_blocks_open_redirect(self):
        client = app.test_client()
        response = login(
            client, ADMIN_USERNAME, ADMIN_PASSWORD,
            next_url="https://evil.example/phish",
        )
        self.assertEqual(response.status_code, 302)
        location = response.headers["Location"]
        parsed = urlparse(location)
        self.assertEqual(parsed.scheme, "")
        self.assertEqual(parsed.netloc, "")
        self.assertNotIn("evil.example", location)

    def test_admin_login_allows_local_next(self):
        client = app.test_client()
        response = login(client, ADMIN_USERNAME, ADMIN_PASSWORD, next_url="/stats")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/stats")

    def test_logout_is_post_only(self):
        client = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)
        self.assertEqual(client.get("/logout").status_code, 405)
        response = post_with_csrf(client, "/logout", page_url="/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_note_created_by_uses_current_user_not_hardcoded_admin(self):
        client = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)
        note_date = (date.today() - timedelta(days=5)).isoformat()
        response = post_with_csrf(
            client,
            f"/notes/date/{note_date}",
            {"content": "phase1 note test"},
            page_url=f"/notes/date/{note_date}",
        )
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            note = Note.query.filter_by(content="phase1 note test").first()
            self.assertIsNotNone(note)
            self.assertEqual(note.created_by, ADMIN_USERNAME)


class TemplateCsrfTests(unittest.TestCase):
    def test_every_post_form_has_csrf_token(self):
        missing = []
        for template in sorted((REPO_ROOT / "templates").glob("*.html")):
            text = template.read_text(encoding="utf-8")
            for match in re.finditer(r"<form\b[^>]*>", text, flags=re.I):
                if re.search(r"method\s*=\s*[\"']POST[\"']", match.group(0), flags=re.I):
                    following = text[match.end():match.end() + 300]
                    if "csrf_token" not in following:
                        missing.append(f"{template.name}: {match.group(0)[:80]}")
        self.assertEqual(missing, [])

    def test_dish_name_is_not_interpolated_into_inline_javascript(self):
        text = (REPO_ROOT / "templates" / "dishes.html").read_text(encoding="utf-8")
        self.assertNotIn("onclick=\"deleteDish(", text)
        self.assertIn("data-dish-name=", text)


class WorkerAccessTests(unittest.TestCase):
    def setUp(self):
        self.client = logged_in_client(WORKER_USERNAME, WORKER_PASSWORD)

    def test_worker_can_add_dish(self):
        response = post_with_csrf(
            self.client,
            "/dishes",
            {
                "name_ru": "Worker Test Dish Phase1",
                "name_en": "Worker Test Dish",
                "category": "SOUP",
                "default_price": "111",
            },
            page_url="/dishes",
        )
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            self.assertIsNotNone(
                Dish.query.filter_by(name_ru="Worker Test Dish Phase1").first()
            )

    def test_worker_can_save_bakery_and_add_supply(self):
        with app.app_context():
            if not BakeryItem.query.filter_by(name="Worker Bakery Phase1").first():
                db.session.add(BakeryItem(name="Worker Bakery Phase1", buying_price=10, selling_price=15))
                db.session.commit()
                item_id = BakeryItem.query.filter_by(name="Worker Bakery Phase1").first().id
            else:
                item_id = BakeryItem.query.filter_by(name="Worker Bakery Phase1").first().id
        today = date.today().isoformat()
        with app.app_context():
            all_ids = [i.id for i in BakeryItem.query.all()]
        bakery_data = {"date": today}
        for other_id in all_ids:
            bakery_data[f"bought_{other_id}"] = "3" if other_id == item_id else "0"
            bakery_data[f"sold_{other_id}"] = "5" if other_id == item_id else "0"
        response = post_with_csrf(
            self.client,
            "/bakery",
            bakery_data,
            page_url="/bakery",
        )
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            # "Sold more than bought" stays allowed.
            self.assertIsNotNone(
                DailyBakeryRecord.query.filter_by(item_id=item_id, pieces_sold=5).first()
            )
        response = post_with_csrf(
            self.client, "/supplies/add", {"name": "Worker Supply Phase1"}, page_url="/supplies"
        )
        self.assertEqual(response.status_code, 302)

    def test_worker_cannot_manage_checklist_template(self):
        self.assertEqual(self.client.get("/checklist/manage").status_code, 403)
        token = extract_csrf(self.client.get("/"))
        response = self.client.post(
            "/checklist/manage",
            data={"csrf_token": token, "new_text": "Worker should not add this"},
        )
        self.assertEqual(response.status_code, 403)

    def test_worker_cannot_edit_bakery_prices(self):
        self.assertEqual(self.client.get("/bakery/edit_prices").status_code, 403)

    def test_worker_cannot_edit_or_delete_notes(self):
        admin = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)
        note_date = (date.today() - timedelta(days=4)).isoformat()
        post_with_csrf(
            admin,
            f"/notes/date/{note_date}",
            {"content": "worker note protection"},
            page_url=f"/notes/date/{note_date}",
        )
        with app.app_context():
            note = Note.query.filter_by(content="worker note protection").first()
            note_id = note.id
        self.assertEqual(self.client.get(f"/notes/{note_id}/edit").status_code, 403)
        response = post_with_csrf(
            self.client,
            f"/notes/date/{note_date}",
            {"content": "worker overwrite attempt"},
            page_url=f"/notes/date/{note_date}",
        )
        self.assertEqual(response.status_code, 403)
        response = post_with_csrf(
            self.client, f"/notes/{note_id}/delete", page_url=f"/notes/date/{note_date}"
        )
        self.assertEqual(response.status_code, 403)

    def test_admin_only_routes_still_work_for_admin(self):
        admin = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)
        self.assertEqual(admin.get("/checklist/manage").status_code, 200)
        self.assertEqual(admin.get("/bakery/edit_prices").status_code, 200)
        # Admin can add a checklist template item.
        response = post_with_csrf(
            admin,
            "/checklist/manage",
            {"new_text": "Admin checklist phase1"},
            page_url="/checklist/manage",
        )
        self.assertEqual(response.status_code, 200)
        with app.app_context():
            self.assertIsNotNone(
                ChecklistItem.query.filter_by(text="Admin checklist phase1").first()
            )


class DemoAccessTests(unittest.TestCase):
    def setUp(self):
        self.client = logged_in_client(DEMO_USERNAME, DEMO_PASSWORD)

    def test_demo_can_view_pages(self):
        for url in ("/", "/dishes", "/bakery", "/checklist", "/notes", "/stats",
                    "/supplies", "/reminders", "/bakery/stats"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_demo_cannot_use_write_endpoints(self):
        today = date.today().isoformat()
        cases = [
            ("/dishes", {"name_ru": "Demo Dish", "category": "SOUP", "default_price": "10"}),
            ("/bakery", {"date": today}),
            ("/checklist", {"checklist_date": today}),
            ("/supplies/add", {"name": "Demo Supply"}),
            ("/reminders", {"title": "Demo Reminder"}),
            (f"/notes/date/{today}", {"content": "demo note"}),
            ("/menu/today", {}),
            (f"/complex/{today}/edit", {"fixed_price": "420"}),
        ]
        for url, data in cases:
            with self.subTest(url=url):
                response = post_with_csrf(self.client, url, data, page_url="/")
                self.assertEqual(response.status_code, 403)

    def test_demo_blocked_from_bakery_csv_exports(self):
        self.assertEqual(self.client.get("/bakery/export").status_code, 403)
        self.assertEqual(
            self.client.get(
                "/bakery/export_day?date=" + date.today().isoformat()
            ).status_code,
            403,
        )

    def test_demo_blocked_from_checklist_manage_get(self):
        self.assertEqual(self.client.get("/checklist/manage").status_code, 403)

    def test_demo_pages_have_no_write_controls(self):
        dishes_page = self.client.get("/dishes").get_data(as_text=True)
        self.assertNotIn("Add Dish", dishes_page)
        self.assertNotIn("delete-dish-btn", dishes_page)
        bakery_page = self.client.get("/bakery").get_data(as_text=True)
        self.assertNotIn("Export day CSV", bakery_page)
        self.assertNotIn("Сохранить / Save", bakery_page)
        checklist_page = self.client.get("/checklist").get_data(as_text=True)
        self.assertNotIn("Save changes", checklist_page)


class BakeryStatsTests(unittest.TestCase):
    def test_bakery_stats_uses_get_parameters(self):
        admin = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)
        with app.app_context():
            item = BakeryItem.query.filter_by(name="Stats Phase1 Item").first()
            if item is None:
                item = BakeryItem(name="Stats Phase1 Item", buying_price=10, selling_price=20)
                db.session.add(item)
                db.session.commit()
            day = date.today()
            if not DailyBakeryRecord.query.filter_by(date=day, item_id=item.id).first():
                db.session.add(DailyBakeryRecord(
                    date=day, item_id=item.id, pieces_bought=4, pieces_sold=2,
                    buying_price_snapshot=10, selling_price_snapshot=20,
                ))
                db.session.commit()
        start = (date.today() - timedelta(days=7)).isoformat()
        end = date.today().isoformat()
        response = admin.get(f"/bakery/stats?start_date={start}&end_date={end}")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Stats Phase1 Item", response.get_data(as_text=True))
        token = extract_csrf(admin.get("/"))
        response = admin.post(
            "/bakery/stats",
            data={"csrf_token": token, "start_date": start, "end_date": end},
        )
        self.assertEqual(response.status_code, 405)


class FetchCsrfTests(unittest.TestCase):
    def test_dish_delete_requires_csrf_header(self):
        admin = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)
        with app.app_context():
            dish = Dish.query.filter_by(name_ru="Fetch Delete Phase1").first()
            if dish is None:
                dish = Dish(
                    name_ru="Fetch Delete Phase1", name_en="", category="OTHER",
                    default_price=10, is_active=True,
                )
                db.session.add(dish)
                db.session.commit()
            dish_id = dish.id
        # Without the token: rejected.
        response = admin.post(f"/dishes/{dish_id}/delete")
        self.assertEqual(response.status_code, 400)
        # With the X-CSRFToken header (as the dishes page fetch sends): works.
        token = extract_csrf(admin.get("/dishes"))
        response = admin.post(
            f"/dishes/{dish_id}/delete", headers={"X-CSRFToken": token}
        )
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            self.assertIsNone(Dish.query.get(dish_id))


class Phase2FreshDatabaseTests(unittest.TestCase):
    def test_fresh_empty_database_serves_login_and_dashboard(self):
        fresh_dir = tempfile.mkdtemp()
        fresh_db = os.path.join(fresh_dir, "fresh.db").replace("\\", "/")
        env = os.environ.copy()
        env["DATABASE_URL"] = "sqlite:///" + fresh_db
        env["PYTHONPATH"] = str(REPO_ROOT)
        script = (
            "import app as m;"
            "from sqlalchemy import inspect;"
            "ctx = m.app.app_context(); ctx.push();"
            "tables = set(inspect(m.db.engine).get_table_names());"
            "expected = {'dish','daily_menu','menu_item','complex_lunch_menu',"
            "'complex_lunch_item','supply_item','manual_reminder','note',"
            "'checklist_item','daily_checklist','bakery_item','daily_bakery_record'};"
            "assert expected <= tables, tables;"
            "c = m.app.test_client();"
            "assert c.get('/login').status_code == 200;"
            "assert c.get('/').status_code == 302;"
            "print('FRESH_OK')"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True, text=True, env=env, cwd=fresh_dir,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("FRESH_OK", result.stdout)


class Phase2TimezoneTests(unittest.TestCase):
    def test_today_uses_configured_timezone(self):
        from datetime import datetime as dt, timezone as tz
        moment = dt(2026, 1, 1, 2, 0, tzinfo=tz.utc)
        original = app.config.get("APP_TIMEZONE")
        try:
            app.config["APP_TIMEZONE"] = "America/New_York"
            self.assertEqual(today(now=moment), date(2025, 12, 31))
            app.config["APP_TIMEZONE"] = "Europe/Moscow"
            self.assertEqual(today(now=moment), date(2026, 1, 1))
            app.config["APP_TIMEZONE"] = "No/Such_Zone"
            with self.assertRaises(RuntimeError):
                today(now=moment)
        finally:
            app.config["APP_TIMEZONE"] = original


class Phase2GetDoesNotWriteTests(unittest.TestCase):
    def setUp(self):
        self.client = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)

    def test_get_editors_do_not_create_records(self):
        with app.app_context():
            daily_before = DailyMenu.query.count()
            complex_before = ComplexLunchMenu.query.count()
        self.assertEqual(self.client.get("/menu/2099-08-08/edit").status_code, 200)
        self.assertEqual(self.client.get("/complex/2099-08-08/edit").status_code, 200)
        self.assertEqual(self.client.get("/menu/today").status_code, 200)
        with app.app_context():
            self.assertEqual(DailyMenu.query.count(), daily_before)
            self.assertEqual(ComplexLunchMenu.query.count(), complex_before)

    def test_get_checklist_for_new_date_creates_no_rows(self):
        future = "2099-10-10"
        response = self.client.get(f"/checklist?date={future}")
        self.assertEqual(response.status_code, 200)
        with app.app_context():
            target = date(2099, 10, 10)
            self.assertEqual(DailyChecklist.query.filter_by(date=target).count(), 0)

    def test_invalid_dates_rejected(self):
        self.assertEqual(self.client.get("/checklist?date=garbage").status_code, 400)
        self.assertEqual(self.client.get("/bakery?date=garbage").status_code, 400)
        self.assertEqual(
            self.client.get("/bakery/stats?start_date=garbage").status_code, 400
        )
        self.assertEqual(
            self.client.get("/bakery/export_day?date=garbage").status_code, 400
        )


class Phase2DishValidationTests(unittest.TestCase):
    def setUp(self):
        self.client = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)

    def test_dish_validation_rejects_bad_input_and_keeps_values(self):
        token = extract_csrf(self.client.get("/dishes"))
        bad_posts = [
            ({"name_ru": "", "category": "MAIN", "default_price": "100"}, "required"),
            ({"name_ru": "Validation Dish A", "category": "MAIN", "default_price": "abc"}, "positive"),
            ({"name_ru": "Validation Dish B", "category": "MAIN", "default_price": "0"}, "positive"),
            ({"name_ru": "Validation Dish C", "category": "MAIN", "default_price": "-5"}, "positive"),
            ({"name_ru": "Validation Dish D", "category": "BOGUS", "default_price": "100"}, "valid category"),
            ({"name_ru": "Validation Dish E", "category": "MAIN", "default_price": ""}, "positive"),
        ]
        for data, message in bad_posts:
            response = self.client.post("/dishes", data={"csrf_token": token, **data})
            self.assertEqual(response.status_code, 200, data)
            body = response.get_data(as_text=True)
            self.assertIn(message, body)
            if data["name_ru"]:
                self.assertIn(data["name_ru"], body)
        with app.app_context():
            for data, _msg in bad_posts:
                if data["name_ru"]:
                    self.assertIsNone(Dish.query.filter_by(name_ru=data["name_ru"]).first())

    def test_duplicate_dish_rejected_case_insensitive_cyrillic(self):
        with app.app_context():
            if not Dish.query.filter_by(name_ru="Суп Дубликат Тест").first():
                db.session.add(Dish(name_ru="Суп Дубликат Тест", name_en="",
                                    category="SOUP", default_price=100, is_active=True))
                db.session.commit()
        token = extract_csrf(self.client.get("/dishes"))
        response = self.client.post("/dishes", data={
            "csrf_token": token, "name_ru": "суп дубликат тест",
            "category": "SOUP", "default_price": "100",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn("already exists", response.get_data(as_text=True))

    def test_edit_dish_validation_keeps_stored_values(self):
        with app.app_context():
            dish = Dish.query.filter_by(name_ru="Validation Edit Dish").first()
            if dish is None:
                dish = Dish(name_ru="Validation Edit Dish", name_en="", category="MAIN",
                            default_price=100, is_active=True)
                db.session.add(dish)
                db.session.commit()
            dish_id = dish.id
        token = extract_csrf(self.client.get(f"/dishes/{dish_id}/edit"))
        response = self.client.post(f"/dishes/{dish_id}/edit", data={
            "csrf_token": token, "name_ru": "Validation Edit Dish",
            "category": "MAIN", "default_price": "-3", "is_active": "on",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn("positive whole number", response.get_data(as_text=True))
        with app.app_context():
            stored = db.session.get(Dish, dish_id)
            self.assertEqual(stored.default_price, 100)


class Phase2MenuSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.client = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)

    def _make_dish(self, name_ru, name_en="", price=100):
        with app.app_context():
            dish = Dish.query.filter_by(name_ru=name_ru).first()
            if dish is None:
                dish = Dish(name_ru=name_ru, name_en=name_en, category="SOUP",
                            default_price=price, is_active=True)
                db.session.add(dish)
                db.session.commit()
            return dish.id

    def test_menu_save_validation_blank_and_text_price(self):
        dish_id = self._make_dish("Menu Validation Soup")
        token = extract_csrf(self.client.get("/menu/2099-03-03/edit"))
        for bad_price in ("", "abc", "0", "-10"):
            response = self.client.post("/menu/2099-03-03/edit", data={
                "csrf_token": token, f"dish_{dish_id}": "on", f"price_{dish_id}": bad_price,
            })
            self.assertEqual(response.status_code, 200, bad_price)
            body = response.get_data(as_text=True)
            self.assertIn("positive whole number", body)
            self.assertIn("checked", body)
        with app.app_context():
            self.assertIsNone(DailyMenu.query.filter_by(date=date(2099, 3, 3)).first())

    def test_rename_keeps_past_snapshot_future_uses_current(self):
        dish_id = self._make_dish("Snapshot Soup", "Snapshot EN")
        token = extract_csrf(self.client.get("/menu/2020-06-15/edit"))
        saved = self.client.post("/menu/2020-06-15/edit", data={
            "csrf_token": token, f"dish_{dish_id}": "on", f"price_{dish_id}": "100",
        })
        self.assertEqual(saved.status_code, 302)
        with app.app_context():
            db.session.get(Dish, dish_id).name_ru = "Renamed Soup"
            db.session.commit()
        body = self.client.get("/menu/2020-06-15/print-main").get_data(as_text=True)
        self.assertIn("Snapshot Soup", body)
        self.assertNotIn("Renamed Soup", body)
        # Re-saving the past menu keeps the snapshot.
        token = extract_csrf(self.client.get("/menu/2020-06-15/edit"))
        resaved = self.client.post("/menu/2020-06-15/edit", data={
            "csrf_token": token, f"dish_{dish_id}": "on", f"price_{dish_id}": "110",
        })
        self.assertEqual(resaved.status_code, 302)
        body = self.client.get("/menu/2020-06-15/print-main").get_data(as_text=True)
        self.assertIn("Snapshot Soup", body)
        self.assertNotIn("Renamed Soup", body)
        # A future menu takes the current dish name.
        token = extract_csrf(self.client.get("/menu/2099-11-11/edit"))
        saved = self.client.post("/menu/2099-11-11/edit", data={
            "csrf_token": token, f"dish_{dish_id}": "on", f"price_{dish_id}": "100",
        })
        self.assertEqual(saved.status_code, 302)
        body = self.client.get("/menu/2099-11-11/print-main").get_data(as_text=True)
        self.assertIn("Renamed Soup", body)

    def test_deactivated_dish_stays_on_menu_on_resave(self):
        dish_id = self._make_dish("Leaving Soup")
        token = extract_csrf(self.client.get("/menu/2099-05-05/edit"))
        self.client.post("/menu/2099-05-05/edit", data={
            "csrf_token": token, f"dish_{dish_id}": "on", f"price_{dish_id}": "100",
        })
        with app.app_context():
            db.session.get(Dish, dish_id).is_active = False
            db.session.commit()
        body = self.client.get("/menu/2099-05-05/edit").get_data(as_text=True)
        self.assertIn("Leaving Soup", body)
        self.assertIn("Inactive", body)
        token = extract_csrf(self.client.get("/menu/2099-05-05/edit"))
        response = self.client.post("/menu/2099-05-05/edit", data={
            "csrf_token": token, f"dish_{dish_id}": "on", f"price_{dish_id}": "100",
        })
        self.assertEqual(response.status_code, 302)
        body = self.client.get("/menu/2099-05-05/print-main").get_data(as_text=True)
        self.assertIn("Leaving Soup", body)


class Phase2ComplexTests(unittest.TestCase):
    def setUp(self):
        self.client = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)

    def test_complex_save_preserves_name_en_and_validates_price(self):
        with app.app_context():
            menu = ComplexLunchMenu.query.filter_by(date=date(2099, 7, 7)).first()
            if menu is None:
                menu = ComplexLunchMenu(date=date(2099, 7, 7), fixed_price=420)
                db.session.add(menu)
                db.session.flush()
                db.session.add(ComplexLunchItem(
                    menu_id=menu.id, category="first", name_ru="Keep Soup",
                    name_en="Keep Soup EN", position=0))
                db.session.commit()
        token = extract_csrf(self.client.get("/complex/2099-07-07/edit"))
        for bad_price in ("", "abc", "0", "-1"):
            bad = self.client.post("/complex/2099-07-07/edit", data={
                "csrf_token": token, "fixed_price": bad_price,
                "first_custom": "Keep Soup",
            })
            self.assertEqual(bad.status_code, 200, bad_price)
            self.assertIn("positive whole number", bad.get_data(as_text=True))
            with app.app_context():
                stored = ComplexLunchMenu.query.filter_by(date=date(2099, 7, 7)).first()
                self.assertEqual(stored.fixed_price, 420)
                self.assertEqual(len(stored.first_courses), 1)
        saved = self.client.post("/complex/2099-07-07/edit", data={
            "csrf_token": token, "fixed_price": "430",
            "first_custom": "Keep Soup", "salad_custom": "New Salad",
        })
        self.assertEqual(saved.status_code, 302)
        with app.app_context():
            stored = ComplexLunchMenu.query.filter_by(date=date(2099, 7, 7)).first()
            self.assertEqual(stored.fixed_price, 430)
            self.assertEqual(stored.first_courses[0].name_en, "Keep Soup EN")

    def test_complex_print_hides_empty_sections(self):
        token = extract_csrf(self.client.get("/complex/2099-06-06/edit"))
        response = self.client.post("/complex/2099-06-06/edit", data={
            "csrf_token": token, "fixed_price": "420", "first_custom": "Only Soup Dish",
        })
        self.assertEqual(response.status_code, 302)
        body = self.client.get("/complex/2099-06-06/print").get_data(as_text=True)
        self.assertIn("Первое", body)
        self.assertNotIn("Второе", body)
        self.assertNotIn("Гарнир", body)
        self.assertNotIn("Салат", body)
        self.assertNotIn("Компот", body)


class Phase2BakeryTests(unittest.TestCase):
    def setUp(self):
        self.client = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)

    def _item(self, name, buy=10, sell=20):
        with app.app_context():
            item = BakeryItem.query.filter_by(name=name).first()
            if item is None:
                item = BakeryItem(name=name, buying_price=buy, selling_price=sell)
                db.session.add(item)
                db.session.commit()
            return item.id

    def test_blank_negative_and_text_quantities_rejected(self):
        item_id = self._item("Validation Bakery Phase2")
        target = date(2099, 12, 1)
        token = extract_csrf(self.client.get("/bakery"))
        for data in (
            {"date": "2099-12-01", f"bought_{item_id}": "", f"sold_{item_id}": "1"},
            {"date": "2099-12-01", f"bought_{item_id}": "-2", f"sold_{item_id}": "1"},
            {"date": "2099-12-01", f"bought_{item_id}": "2", f"sold_{item_id}": "abc"},
        ):
            response = self.client.post(
                "/bakery", data={"csrf_token": token, **data}
            )
            self.assertEqual(response.status_code, 400, data)
        with app.app_context():
            self.assertIsNone(
                DailyBakeryRecord.query.filter_by(date=target, item_id=item_id).first()
            )

    def test_bakery_page_uses_price_snapshots_for_past_days(self):
        item_id = self._item("Snapshot Bakery Phase2", buy=99, sell=111)
        target = date(2020, 1, 2)
        with app.app_context():
            if not DailyBakeryRecord.query.filter_by(date=target, item_id=item_id).first():
                db.session.add(DailyBakeryRecord(
                    date=target, item_id=item_id, pieces_bought=3, pieces_sold=2,
                    buying_price_snapshot=7, selling_price_snapshot=13))
                db.session.commit()
        body = self.client.get("/bakery?date=2020-01-02").get_data(as_text=True)
        # Snapshot prices 7/13 and totals 21/26, not today's master prices.
        self.assertIn(">7<", body)
        self.assertIn(">13<", body)
        self.assertIn(">21<", body)
        self.assertIn(">26<", body)
        self.assertNotIn(">99<", body)
        self.assertNotIn(">111<", body)

    def test_edit_bakery_prices_validates_all_or_nothing(self):
        item_id = self._item("Prices Bakery Phase2", buy=10, sell=20)
        token = extract_csrf(self.client.get("/bakery/edit_prices"))
        response = self.client.post("/bakery/edit_prices", data={
            "csrf_token": token, f"bp_{item_id}": "-1", f"sp_{item_id}": "25",
        })
        self.assertEqual(response.status_code, 400)
        with app.app_context():
            item = db.session.get(BakeryItem, item_id)
            self.assertEqual(item.buying_price, 10)
            self.assertEqual(item.selling_price, 20)


class Phase2DashboardPrintLinkTests(unittest.TestCase):
    def test_print_links_disabled_without_items(self):
        client = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)
        target = today() + timedelta(days=1)
        with app.app_context():
            menu = DailyMenu.query.filter_by(date=target).first()
            if menu is None:
                menu = DailyMenu(date=target)
                db.session.add(menu)
                db.session.commit()
            menu_id = menu.id
        body = client.get("/").get_data(as_text=True)
        self.assertNotIn(f'href="/menu/{target.isoformat()}/print-main"', body)
        self.assertNotIn(f'href="/complex/{target.isoformat()}/print"', body)
        self.assertIn("disabled", body)
        with app.app_context():
            dish = Dish.query.filter_by(name_ru="Print Link Dish").first()
            if dish is None:
                dish = Dish(name_ru="Print Link Dish", name_en="", category="MAIN",
                            default_price=100, is_active=True)
                db.session.add(dish)
                db.session.flush()
            if not MenuItem.query.filter_by(daily_menu_id=menu_id, dish_id=dish.id).first():
                db.session.add(MenuItem(daily_menu_id=menu_id, dish_id=dish.id,
                                        category="MAIN", price_rub=100,
                                        name_ru=dish.name_ru, name_en=""))
                db.session.commit()
        body = client.get("/").get_data(as_text=True)
        self.assertIn(f'href="/menu/{target.isoformat()}/print-main"', body)
        self.assertNotIn(f'href="/complex/{target.isoformat()}/print"', body)


class Phase2ChecklistAndMiscValidationTests(unittest.TestCase):
    def setUp(self):
        self.client = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)

    def test_checklist_tick_then_untick(self):
        with app.app_context():
            item = ChecklistItem.query.filter_by(text="Tick Test Phase2").first()
            if item is None:
                item = ChecklistItem(text="Tick Test Phase2", position=999, is_active=True)
                db.session.add(item)
                db.session.commit()
            item_id = item.id
        target = date(2099, 4, 4)
        token = extract_csrf(self.client.get("/checklist?date=2099-04-04"))
        response = self.client.post("/checklist", data={
            "csrf_token": token, "checklist_date": "2099-04-04",
            f"item_{item_id}": "on",
        })
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            row = DailyChecklist.query.filter_by(date=target, checklist_item_id=item_id).first()
            self.assertIsNotNone(row)
            self.assertTrue(row.is_completed)
        token = extract_csrf(self.client.get("/checklist?date=2099-04-04"))
        response = self.client.post("/checklist", data={
            "csrf_token": token, "checklist_date": "2099-04-04",
        })
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            row = DailyChecklist.query.filter_by(date=target, checklist_item_id=item_id).first()
            self.assertFalse(row.is_completed)

    def test_reminder_invalid_due_date_and_supply_bad_id_rejected(self):
        token = extract_csrf(self.client.get("/reminders"))
        response = self.client.post("/reminders", data={
            "csrf_token": token, "title": "Bad Date Reminder", "due_date": "garbage",
        })
        self.assertEqual(response.status_code, 400)
        token = extract_csrf(self.client.get("/supplies"))
        response = self.client.post("/supplies", data={
            "csrf_token": token, "supply_id": "abc", "is_sufficient": "True",
        })
        self.assertEqual(response.status_code, 400)
        response = self.client.post("/supplies/add", data={
            "csrf_token": token, "name": "   ",
        })
        self.assertEqual(response.status_code, 400)


class Phase2MigrationTests(unittest.TestCase):
    def test_migration_fills_snapshots_backs_up_and_refuses_missing(self):
        import sqlite3
        from pathlib import Path
        import migrate_menu_item_names as migration

        db_path = Path(_TEST_TMP_DIR.name) / "old_schema.db"
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE dish (id INTEGER PRIMARY KEY, name_ru VARCHAR(100), name_en VARCHAR(100))")
        conn.execute("CREATE TABLE menu_item (id INTEGER PRIMARY KEY, daily_menu_id INTEGER, "
                     "dish_id INTEGER, category VARCHAR(20), price_rub INTEGER, position INTEGER)")
        conn.execute("INSERT INTO dish VALUES (1, 'Старое Название', 'Old Name')")
        conn.execute("INSERT INTO menu_item VALUES (1, 1, 1, 'SOUP', 100, 0)")
        conn.commit()
        conn.close()

        backup = migration.migrate(db_path)
        self.assertTrue(backup.is_file())
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT name_ru, name_en FROM menu_item WHERE id = 1").fetchone()
        conn.close()
        self.assertEqual(row, ("Старое Название", "Old Name"))

        # Idempotent second run.
        migration.migrate(db_path)
        conn = sqlite3.connect(db_path)
        self.assertEqual(conn.execute("SELECT name_ru FROM menu_item WHERE id = 1").fetchone(),
                         ("Старое Название",))
        conn.close()

        with self.assertRaises(SystemExit):
            migration.migrate(Path(_TEST_TMP_DIR.name) / "missing.db")


class Phase3MenuEditorUiTests(unittest.TestCase):
    def setUp(self):
        self.client = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)

    def test_menu_editor_search_collapse_sticky_and_enter_guard(self):
        body = self.client.get("/menu/2099-11-11/edit").get_data(as_text=True)
        self.assertIn('id="menu-search"', body)
        self.assertIn('type="search"', body)
        self.assertIn("data-search-text=", body)
        self.assertIn('data-bs-toggle="collapse"', body)
        self.assertIn('id="selected-count"', body)
        self.assertIn("sticky-bottom", body)
        self.assertIn("dish-checkbox", body)
        self.assertIn("addEventListener('keydown'", body)
        self.assertIn("event.preventDefault()", body)

        demo = logged_in_client(DEMO_USERNAME, DEMO_PASSWORD)
        demo_body = demo.get("/menu/2099-11-11/edit").get_data(as_text=True)
        self.assertIn('id="selected-count"', demo_body)
        self.assertNotIn("Save Menu for", demo_body)

    def test_copy_previous_daily_menu_prefills_without_saving(self):
        with app.app_context():
            dish_a = Dish.query.filter_by(name_ru="Copy Dish A").first()
            if dish_a is None:
                dish_a = Dish(name_ru="Copy Dish A", name_en="", category="SOUP",
                              default_price=100, is_active=True)
                db.session.add(dish_a)
                db.session.commit()
            a_id = dish_a.id
        token = extract_csrf(self.client.get("/menu/2019-01-10/edit"))
        saved = self.client.post("/menu/2019-01-10/edit", data={
            "csrf_token": token, f"dish_{a_id}": "on", f"price_{a_id}": "111",
        })
        self.assertEqual(saved.status_code, 302)

        body = self.client.get("/menu/2019-01-20/edit").get_data(as_text=True)
        self.assertIn("copy_from=2019-01-10", body)

        copy_page = self.client.get("/menu/2019-01-20/edit?copy_from=2019-01-10")
        body = copy_page.get_data(as_text=True)
        self.assertIn("Copy Dish A", body)
        self.assertIn('value="111"', body)
        self.assertIn('name="copy_from" value="2019-01-10"', body)
        with app.app_context():
            self.assertIsNone(DailyMenu.query.filter_by(date=date(2019, 1, 20)).first())

    def test_copy_previous_complex_prefills_without_saving(self):
        token = extract_csrf(self.client.get("/complex/2019-02-05/edit"))
        self.assertNotIn("Copy previous complex lunch",
                         self.client.get("/complex/2019-02-05/edit").get_data(as_text=True))
        saved = self.client.post("/complex/2019-02-10/edit", data={
            "csrf_token": token, "fixed_price": "500", "first_custom": "Copy Soup X",
        })
        self.assertEqual(saved.status_code, 302)
        with app.app_context():
            source = ComplexLunchMenu.query.filter_by(date=date(2019, 2, 10)).one()
            source.first_courses[0].name_en = "Copy Soup EN"
            db.session.commit()

        body = self.client.get("/complex/2019-02-20/edit").get_data(as_text=True)
        self.assertIn("copy_from=2019-02-10", body)

        copy_page = self.client.get("/complex/2019-02-20/edit?copy_from=2019-02-10")
        body = copy_page.get_data(as_text=True)
        self.assertIn("Copy Soup X", body)
        self.assertIn('value="500"', body)
        self.assertIn('name="copy_from" value="2019-02-10"', body)
        with app.app_context():
            self.assertIsNone(ComplexLunchMenu.query.filter_by(date=date(2019, 2, 20)).first())

        token = extract_csrf(copy_page)
        saved = self.client.post("/complex/2019-02-20/edit", data={
            "csrf_token": token, "copy_from": "2019-02-10", "fixed_price": "510",
            "first_custom": "Copy Soup X",
        })
        self.assertEqual(saved.status_code, 302)
        with app.app_context():
            stored = ComplexLunchMenu.query.filter_by(date=date(2019, 2, 20)).first()
            self.assertEqual(stored.first_courses[0].name_en, "Copy Soup EN")


class Phase3FlashAndLabelsTests(unittest.TestCase):
    def setUp(self):
        self.client = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)

    def test_flash_messages_and_category_labels(self):
        token = extract_csrf(self.client.get("/dishes"))
        added = self.client.post("/dishes", data={
            "csrf_token": token, "name_ru": "Flash Soup", "name_en": "",
            "category": "SOUP", "default_price": "100",
        }, follow_redirects=True)
        body = added.get_data(as_text=True)
        self.assertIn("Dish added.", body)
        self.assertIn("<td>Суп</td>", body)
        self.assertNotIn("<td>SOUP</td>", body)
        with app.app_context():
            dish_id = Dish.query.filter_by(name_ru="Flash Soup").one().id

        token = extract_csrf(self.client.get("/dishes"))
        edited = self.client.post(f"/dishes/{dish_id}/edit", data={
            "csrf_token": token, "name_ru": "Flash Soup", "name_en": "",
            "category": "SOUP", "default_price": "120", "is_active": "on",
        }, follow_redirects=True)
        self.assertIn("Dish updated.", edited.get_data(as_text=True))

        # Deleting a dish that appears in a menu is refused with an explanation.
        with app.app_context():
            menu = DailyMenu.query.filter_by(date=date(2099, 10, 10)).first()
            if menu is None:
                menu = DailyMenu(date=date(2099, 10, 10))
                db.session.add(menu)
                db.session.flush()
                db.session.add(MenuItem(daily_menu_id=menu.id, dish_id=dish_id,
                                        category="SOUP", price_rub=120,
                                        name_ru="Flash Soup", name_en=""))
                db.session.commit()
        token = extract_csrf(self.client.get("/dishes"))
        response = self.client.post(
            f"/dishes/{dish_id}/delete", headers={"X-CSRFToken": token}
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Cannot delete dish", response.get_data(as_text=True))

    def test_supply_and_checklist_save_flashes(self):
        token = extract_csrf(self.client.get("/supplies"))
        added = self.client.post("/supplies/add", data={
            "csrf_token": token, "name": "Flash Supply Phase3",
        }, follow_redirects=True)
        self.assertIn("Supply added.", added.get_data(as_text=True))

        token = extract_csrf(self.client.get("/checklist"))
        saved = self.client.post("/checklist", data={
            "csrf_token": token, "checklist_date": today().isoformat(),
        }, follow_redirects=True)
        self.assertIn("Checklist saved.", saved.get_data(as_text=True))


class Phase3NavAndRestyleTests(unittest.TestCase):
    def test_nav_highlight_and_responsive_tables(self):
        client = logged_in_client(ADMIN_USERNAME, ADMIN_PASSWORD)
        stats_body = client.get("/stats").get_data(as_text=True)
        self.assertIn("table-responsive", stats_body)
        self.assertTrue(re.search(r'class="nav-link active"[^>]*href="/stats"', stats_body))
        self.assertIn('action="/logout"', stats_body)
        self.assertIn("Logout", stats_body)

        with app.app_context():
            dish = Dish.query.filter_by(name_ru="Restyle Dish").first()
            if dish is None:
                dish = Dish(name_ru="Restyle Dish", name_en="", category="MAIN",
                            default_price=100, is_active=True)
                db.session.add(dish)
                db.session.flush()
                menu = DailyMenu(date=date(2099, 10, 20))
                db.session.add(menu)
                db.session.flush()
                db.session.add(MenuItem(daily_menu_id=menu.id, dish_id=dish.id,
                                        category="MAIN", price_rub=100,
                                        name_ru=dish.name_ru, name_en=""))
                db.session.commit()
            dish_id = dish.id
        history_body = client.get(f"/dish/{dish_id}/price-history").get_data(as_text=True)
        self.assertIn("table-responsive", history_body)
        self.assertTrue(re.search(r'class="nav-link active"[^>]*href="/stats"', history_body))

        edit_body = client.get(f"/dishes/{dish_id}/edit").get_data(as_text=True)
        self.assertIn("form-control", edit_body)
        self.assertIn("form-select", edit_body)


class Phase3SeedAndTemplatesTests(unittest.TestCase):
    def test_seed_parsing_and_import(self):
        import seed
        self.assertEqual(seed.parse_price("ЛОБИО 130p"), ("ЛОБИО", 130))
        self.assertEqual(seed.parse_price("ЛОБИО 130р"), ("ЛОБИО", 130))
        self.assertEqual(seed.parse_price("ЛОБИО"), (None, None))
        self.assertEqual(seed.normalize_category("СУПЫ:"), "SOUP")
        self.assertEqual(seed.normalize_category("ГАРНИРЫ"), "GARNISH")
        self.assertIsNone(seed.normalize_category("ДЕСЕРТЫ"))

        sample = Path(_TEST_TMP_DIR.name) / "seed_sample.txt"
        sample.write_text(
            "СУПЫ:\n\nSeed Test Soup Phase3 90p\nSeed Test Soup Phase3 90p\n",
            encoding="utf-8",
        )
        seed.import_from_text_file(sample)
        with app.app_context():
            matches = Dish.query.filter_by(name_ru="Seed Test Soup Phase3").all()
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0].category, "SOUP")
            self.assertEqual(matches[0].default_price, 90)

    def test_every_template_except_base_is_referenced_by_a_route(self):
        app_text = (REPO_ROOT / "app.py").read_text(encoding="utf-8")
        for template in sorted((REPO_ROOT / "templates").glob("*.html")):
            if template.name == "base.html":
                continue
            self.assertIn(template.name, app_text, template.name)


if __name__ == "__main__":
    unittest.main()
