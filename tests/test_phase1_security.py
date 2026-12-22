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

from app import app, db, BakeryItem, ChecklistItem, DailyBakeryRecord, Dish, Note  # noqa: E402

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
        self.assertEqual(response.status_code, 200)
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
        response = post_with_csrf(
            self.client,
            "/bakery",
            {"date": today, f"bought_{item_id}": "3", f"sold_{item_id}": "5"},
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


if __name__ == "__main__":
    unittest.main()
