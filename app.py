from flask import Flask, abort, flash, make_response, render_template, request, redirect, url_for
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import check_password_hash
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from dotenv import load_dotenv
from datetime import datetime, date, timedelta, timezone
from sqlalchemy import and_
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import os

load_dotenv()

def require_env(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL') or 'sqlite:///cafe.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SECRET_KEY'] = require_env('SECRET_KEY')
app.config['APP_TIMEZONE'] = os.environ.get('APP_TIMEZONE') or 'Europe/Moscow'

csrf = CSRFProtect(app)
db = SQLAlchemy(app)

# Category choices
CATEGORIES = [
    ('SALAD', 'Салат'),
    ('SOUP', 'Суп'),
    ('MAIN', 'Второе блюдо'),
    ('GARNISH', 'Гарнир'),
    ('DRINK', 'Напиток'),
    ('OTHER', 'Прочее')
]

def today(now=None):
    """Current date in the configured time zone (Europe/Moscow by default)."""
    tz_name = app.config.get('APP_TIMEZONE') or 'Europe/Moscow'
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise RuntimeError(f"Invalid APP_TIMEZONE: {tz_name!r}") from exc
    moment = now or datetime.now(timezone.utc)
    return moment.astimezone(tz).date()


def parse_positive_int(value):
    """Return a positive int, or None for blank/text/non-positive input."""
    if value is None:
        return None
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def parse_nonnegative_int(value):
    """Return a non-negative int, or None for blank/text/negative input."""
    if value is None:
        return None
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def parse_form_date(value):
    """Parse YYYY-MM-DD, returning None on blank/invalid input."""
    if not value:
        return None
    try:
        return datetime.strptime(str(value).strip(), '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return None


VALID_CATEGORIES = {code for code, _label in CATEGORIES}

CATEGORY_RU = {
    'SALAD': 'САЛАТЫ',
    'SOUP': 'СУПЫ',
    'MAIN': 'ВТОРЫЕ БЛЮДА',
    'GARNISH': 'ГАРНИРЫ',
    'DRINK': 'НАПИТКИ',
    'OTHER': 'ПРОЧЕЕ'
}

# Models
class Dish(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name_ru = db.Column(db.String(100), nullable=False)
    name_en = db.Column(db.String(100))
    category = db.Column(db.String(20), nullable=False)
    default_price = db.Column(db.Integer, nullable=False)
    is_active = db.Column(db.Boolean, default=True)

class DailyMenu(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, unique=True, nullable=False)
    items = db.relationship('MenuItem', backref='daily_menu', cascade='all, delete-orphan')

class MenuItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    daily_menu_id = db.Column(db.Integer, db.ForeignKey('daily_menu.id'), nullable=False)
    dish_id = db.Column(db.Integer, db.ForeignKey('dish.id'), nullable=False)
    category = db.Column(db.String(20), nullable=False)
    price_rub = db.Column(db.Integer, nullable=False)
    position = db.Column(db.Integer, default=0)
    # Snapshot of the dish name when the menu was saved, so later renames
    # do not rewrite old menus. Nullable for rows predating the migration
    # (run migrate_menu_item_names.py on existing databases).
    name_ru = db.Column(db.String(100))
    name_en = db.Column(db.String(100))
    dish = db.relationship('Dish')

class ComplexLunchItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    menu_id = db.Column(db.Integer, db.ForeignKey('complex_lunch_menu.id'), nullable=False)
    category = db.Column(db.String(20), nullable=False)
    name_ru = db.Column(db.String(100), nullable=False)
    name_en = db.Column(db.String(100))
    position = db.Column(db.Integer, default=0)

class ComplexLunchMenu(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, unique=True, nullable=False)
    fixed_price = db.Column(db.Integer, default=420)

    @property
    def first_courses(self):
        return ComplexLunchItem.query.filter_by(menu_id=self.id, category='first').order_by(ComplexLunchItem.position).all()
    @property
    def second_courses(self):
        return ComplexLunchItem.query.filter_by(menu_id=self.id, category='second').order_by(ComplexLunchItem.position).all()
    @property
    def garnishes(self):
        return ComplexLunchItem.query.filter_by(menu_id=self.id, category='garnish').order_by(ComplexLunchItem.position).all()
    @property
    def salads(self):
        return ComplexLunchItem.query.filter_by(menu_id=self.id, category='salad').order_by(ComplexLunchItem.position).all()
    @property
    def drinks(self):
        return ComplexLunchItem.query.filter_by(menu_id=self.id, category='drink').order_by(ComplexLunchItem.position).all()

# ---------- Supplies and Reminders Models ----------
class SupplyItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    is_sufficient = db.Column(db.Boolean, default=True)  # True = sufficient, False = insufficient

class ManualReminder(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, default='')
    due_date = db.Column(db.Date, nullable=True)
    is_completed = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


# --- Flask-Login User Setup ---
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'

class User(UserMixin):
    def __init__(self, id, username, password_hash, role):
        self.id = id
        self.username = username
        self.password_hash = password_hash
        self.role = role

    @property
    def is_demo(self):
        return self.role == 'demo'

    @property
    def is_admin(self):
        return self.role == 'admin'


def load_configured_users():
    """Accounts come from the environment only; no credentials in code.

    Admin and demo are required. The worker account is optional: set both
    WORKER_USERNAME and WORKER_PASSWORD_HASH to enable it, leave both unset
    to disable it.
    """
    accounts = [
        User(1, require_env('ADMIN_USERNAME'), require_env('ADMIN_PASSWORD_HASH'), role='admin'),
        User(3, require_env('DEMO_USERNAME'), require_env('DEMO_PASSWORD_HASH'), role='demo'),
    ]
    worker_username = os.environ.get('WORKER_USERNAME')
    worker_password_hash = os.environ.get('WORKER_PASSWORD_HASH')
    if bool(worker_username) != bool(worker_password_hash):
        raise RuntimeError(
            "Set both WORKER_USERNAME and WORKER_PASSWORD_HASH to enable the "
            "worker account, or neither to disable it"
        )
    if worker_username:
        accounts.append(User(2, worker_username, worker_password_hash, role='worker'))
    by_id = {user.id: user for user in accounts}
    by_name = {user.username: user for user in accounts}
    return by_id, by_name


users_by_id, users_by_name = load_configured_users()
class Note(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False)
    content = db.Column(db.Text, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    created_by = db.Column(db.String(80), default=None)

    def __repr__(self):
        return f'<Note {self.date} - {self.content[:20]}>'

# ---------- Checklist Models ----------
class ChecklistItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    text = db.Column(db.String(200), nullable=False)
    position = db.Column(db.Integer, default=0)
    is_active = db.Column(db.Boolean, default=True)

class DailyChecklist(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False)
    checklist_item_id = db.Column(db.Integer, db.ForeignKey('checklist_item.id'), nullable=False)
    is_completed = db.Column(db.Boolean, default=False)
    __table_args__ = (db.UniqueConstraint('date', 'checklist_item_id', name='unique_daily_item'),)

#-------------------------------------------------
# ---------- Bakery Inventory Models ----------
class BakeryItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    buying_price = db.Column(db.Integer, nullable=False)   # rubles per piece
    selling_price = db.Column(db.Integer, nullable=False)

class DailyBakeryRecord(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False)
    item_id = db.Column(db.Integer, db.ForeignKey('bakery_item.id'), nullable=False)
    pieces_bought = db.Column(db.Integer, default=0)
    pieces_sold = db.Column(db.Integer, default=0)
    # Snapshots of prices (even though they are constant, good for historical accuracy)
    buying_price_snapshot = db.Column(db.Integer, nullable=False)
    selling_price_snapshot = db.Column(db.Integer, nullable=False)
    __table_args__ = (db.UniqueConstraint('date', 'item_id', name='unique_bakery_date_item'),)

    @property
    def total_buy(self):
        return self.pieces_bought * self.buying_price_snapshot

    @property
    def total_sell(self):
        return self.pieces_sold * self.selling_price_snapshot

    @property
    def pieces_left(self):
        return self.pieces_bought - self.pieces_sold

# ---------- Daily Checklist Routes ----------
def get_or_create_daily_checklist(date):
    """Ensure DailyChecklist records exist for all active items on a given date."""
    active_items = ChecklistItem.query.filter_by(is_active=True).order_by(ChecklistItem.position).all()
    for item in active_items:
        exists = DailyChecklist.query.filter_by(date=date, checklist_item_id=item.id).first()
        if not exists:
            daily = DailyChecklist(date=date, checklist_item_id=item.id, is_completed=False)
            db.session.add(daily)
    db.session.commit()

@app.route('/checklist', methods=['GET', 'POST'])
@login_required
def checklist():
    # Determine the date to work with
    if request.method == 'POST':
        # Date comes from hidden form field
        date_str = request.form.get('checklist_date')
    else:
        # Date comes from query string or default today
        date_str = request.args.get('date')
    
    if not date_str:
        date_str = today().isoformat()

    current_date = parse_form_date(date_str)
    if current_date is None:
        return "Invalid date format. Use YYYY-MM-DD", 400

    if request.method == 'POST':
        # Only a POST (an explicit save) may create rows. Records for all
        # active items are ensured, then every item's tick is set from the
        # submitted checkboxes (an unticked box means not completed).
        get_or_create_daily_checklist(current_date)
        active_items = ChecklistItem.query.filter_by(is_active=True).all()
        for item in active_items:
            daily = DailyChecklist.query.filter_by(date=current_date, checklist_item_id=item.id).first()
            if daily:
                daily.is_completed = f'item_{item.id}' in request.form
        db.session.commit()
        flash("Checklist saved.")
        # Redirect to the same date (GET request) to avoid resubmission
        return redirect(url_for('checklist', date=current_date.isoformat()))

    # GET request: fetch data for display
    active_items = ChecklistItem.query.filter_by(is_active=True).order_by(ChecklistItem.position).all()
    checklist_data = []
    for item in active_items:
        daily = DailyChecklist.query.filter_by(date=current_date, checklist_item_id=item.id).first()
        checklist_data.append({
            'item': item,
            'completed': daily.is_completed if daily else False
        })

    prev_date = current_date - timedelta(days=1)
    next_date = current_date + timedelta(days=1)

    return render_template('checklist.html',
                         current_date=current_date,
                         checklist_data=checklist_data,
                         prev_date=prev_date,
                         next_date=next_date,
                         is_admin=is_admin())

@app.route('/checklist/manage', methods=['GET', 'POST'])
@login_required
def manage_checklist():
    if not is_admin():
        return "Access denied. Only admin can manage checklist template.", 403

    # Handle add new item
    if request.method == 'POST' and 'new_text' in request.form:
        new_text = request.form.get('new_text', '').strip()
        if new_text:
            max_pos = db.session.query(db.func.max(ChecklistItem.position)).scalar() or 0
            item = ChecklistItem(text=new_text, position=max_pos + 1, is_active=True)
            db.session.add(item)
            db.session.commit()
            flash("Checklist item added.")

    # Handle edit
    if request.method == 'POST' and 'edit_id' in request.form:
        try:
            edit_id = int(request.form['edit_id'])
        except (TypeError, ValueError):
            return "Invalid checklist item id.", 400
        new_text = request.form.get('edit_text', '').strip()
        item = ChecklistItem.query.get(edit_id)
        if item and new_text:
            item.text = new_text
            db.session.commit()
            flash("Checklist item updated.")

    # Handle delete (soft delete)
    if request.method == 'POST' and 'delete_id' in request.form:
        try:
            delete_id = int(request.form['delete_id'])
        except (TypeError, ValueError):
            return "Invalid checklist item id.", 400
        item = ChecklistItem.query.get(delete_id)
        if item:
            item.is_active = False
            db.session.commit()
            flash("Checklist item deleted.")

    # Handle reorder (move up/down)
    if request.method == 'POST' and 'move_id' in request.form:
        try:
            move_id = int(request.form['move_id'])
        except (TypeError, ValueError):
            return "Invalid checklist item id.", 400
        direction = request.form.get('direction')  # 'up' or 'down'
        item = ChecklistItem.query.get(move_id)
        if item and item.is_active:
            if direction == 'up':
                prev_item = ChecklistItem.query.filter(ChecklistItem.position < item.position, ChecklistItem.is_active==True).order_by(ChecklistItem.position.desc()).first()
                if prev_item:
                    item.position, prev_item.position = prev_item.position, item.position
                    db.session.commit()
            elif direction == 'down':
                next_item = ChecklistItem.query.filter(ChecklistItem.position > item.position, ChecklistItem.is_active==True).order_by(ChecklistItem.position.asc()).first()
                if next_item:
                    item.position, next_item.position = next_item.position, item.position
                    db.session.commit()

    # Get all active items (ordered) for display
    items = ChecklistItem.query.filter_by(is_active=True).order_by(ChecklistItem.position).all()
    return render_template('manage_checklist.html', items=items)

#---------------------------------------

@login_manager.user_loader
def load_user(user_id):
    try:
        return users_by_id.get(int(user_id))
    except (TypeError, ValueError):
        return None


def is_admin():
    return bool(current_user.is_authenticated and getattr(current_user, 'role', None) == 'admin')


def is_demo_user():
    return bool(current_user.is_authenticated and getattr(current_user, 'role', None) == 'demo')


@app.context_processor
def inject_role_flags():
    return {
        'is_demo': is_demo_user(),
        'role': getattr(current_user, 'role', None) if current_user.is_authenticated else None,
        'category_labels': dict(CATEGORIES),
    }


def is_safe_next_url(target):
    if not target:
        return False
    parsed = urlparse(target)
    return (
        not parsed.scheme
        and not parsed.netloc
        and target.startswith('/')
        and not target.startswith('//')
        and '\\' not in target
    )


@app.before_request
def restrict_demo_to_read_only():
    if not is_demo_user():
        return None
    # Demo may never use these endpoints, not even with GET.
    if request.endpoint in ('bakery_export', 'export_bakery_day', 'manage_checklist'):
        abort(403)
    if request.method == 'GET' or request.endpoint in ('login', 'logout'):
        return None
    abort(403)


# Login & Logout routes
@app.route('/login', methods=['GET', 'POST'])
def login():
    next_page = request.args.get('next') or request.form.get('next')
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        user = users_by_name.get(username)
        if user and password and check_password_hash(user.password_hash, password):
            login_user(user)
            if is_safe_next_url(next_page):
                return redirect(next_page)
            return redirect(url_for('dashboard'))
        else:
            return render_template('login.html', error="Invalid username or password.", next_page=next_page)
    return render_template('login.html', next_page=next_page)

@app.route('/logout', methods=['POST'])
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))

# ---------- Notes routes (admin only) ----------
@app.route('/notes')
@login_required
def notes_list():
    # Allow both admin and worker to view, but controls will be hidden for worker
    all_notes = Note.query.order_by(Note.date.desc()).all()
    notes_by_date = {}
    for note in all_notes:
        notes_by_date[note.date] = note
    return render_template('notes.html', 
                           notes_by_date=notes_by_date, 
                           today=today(),
                           is_admin=is_admin())

@app.route('/notes/date/<date_str>', methods=['GET', 'POST'])
@login_required
def notes_by_date(date_str):
    try:
        target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        return "Invalid date format", 400

    note = Note.query.filter_by(date=target_date).first()
    is_admin_user = is_admin()

    if request.method == 'POST':
        if not is_admin_user:
            return "Access denied. Only admin can edit notes.", 403
        content = request.form.get('content', '').strip()
        if content:
            if note:
                note.content = content
            else:
                note = Note(date=target_date, content=content, created_by=current_user.username)
                db.session.add(note)
            db.session.commit()
            flash("Note saved.")
            return redirect(url_for('notes_by_date', date_str=date_str))
        else:
            return "Note content must not be empty.", 400

    # For GET request or after POST redirect, show the note (read-only if worker)
    return render_template('note_form.html', 
                           date=target_date, 
                           note=note,
                           is_admin=is_admin_user)


@app.route('/notes/<int:note_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_note(note_id):
    if not is_admin():
        return "Access denied. Only admin can edit notes.", 403
    note = Note.query.get_or_404(note_id)
    if request.method == 'POST':
        content = request.form.get('content', '').strip()
        if not content:
            return "Note content must not be empty.", 400
        note.content = content
        db.session.commit()
        flash("Note saved.")
        return redirect(url_for('notes_by_date', date_str=note.date.isoformat()))
    return render_template('note_form.html', 
                           date=note.date, 
                           note=note,
                           is_admin=True)

@app.route('/notes/<int:note_id>/delete', methods=['POST'])
@login_required
def delete_note(note_id):
    if not is_admin():
        return "Access denied. Only admin can delete notes.", 403
    note = Note.query.get_or_404(note_id)
    db.session.delete(note)
    db.session.commit()
    flash("Note deleted.")
    return redirect(url_for('notes_list'))

@app.route('/notes/search', methods=['GET'])
@login_required
def search_notes():
    query = request.args.get('q', '').strip()
    if not query:
        return redirect(url_for('notes_list'))
    results = Note.query.filter(Note.content.contains(query)).order_by(Note.date.desc()).all()
    return render_template('notes_search.html', 
                           results=results, 
                           query=query,
                           is_admin=is_admin())

# Helper functions
def get_menu_for_date(menu_date):
    """Existing menu for the date, or a transient unsaved one (GET must not write)."""
    daily_menu = DailyMenu.query.filter_by(date=menu_date).first()
    if daily_menu is None:
        daily_menu = DailyMenu(date=menu_date)
    return daily_menu


def get_complex_for_date(menu_date):
    """Existing complex menu, or a transient unsaved one (GET must not write)."""
    complex_menu = ComplexLunchMenu.query.filter_by(date=menu_date).first()
    if complex_menu is None:
        complex_menu = ComplexLunchMenu(date=menu_date, fixed_price=420)
    return complex_menu


def menu_editor_dishes(daily_menu):
    """Active dishes plus any inactive dish already on this menu.

    Keeping inactive dishes selectable means re-saving a menu does not
    silently drop them.
    """
    dishes = Dish.query.filter_by(is_active=True).order_by(Dish.category, Dish.name_ru).all()
    seen = {dish.id for dish in dishes}
    for item in daily_menu.items:
        if item.dish and item.dish.id not in seen:
            dishes.append(item.dish)
            seen.add(item.dish.id)
    dishes.sort(key=lambda d: (d.category, d.name_ru or ''))
    return dishes


def save_menu_selection(daily_menu, selected, menu_date):
    """Replace the menu items with [(dish, price), ...]; caller validates first.

    Menus dated in the past keep their saved name snapshots when re-saved;
    today/future menus take the dish's current names.
    """
    preserve_snapshots = menu_date < today() and daily_menu.id is not None
    old_snapshots = {}
    for item in list(daily_menu.items):
        if item.name_ru:
            old_snapshots[item.dish_id] = (item.name_ru, item.name_en or '')
        db.session.delete(item)
    db.session.flush()
    for dish, price in selected:
        if preserve_snapshots and dish.id in old_snapshots:
            snapshot_ru, snapshot_en = old_snapshots[dish.id]
        else:
            snapshot_ru, snapshot_en = dish.name_ru, dish.name_en or ''
        db.session.add(MenuItem(
            daily_menu_id=daily_menu.id,
            dish_id=dish.id,
            category=dish.category,
            price_rub=price,
            position=0,
            name_ru=snapshot_ru,
            name_en=snapshot_en,
        ))
    db.session.commit()


def menu_editor_response(menu_date, template_name):
    daily_menu = get_menu_for_date(menu_date)

    # Optional copy-from prefill (GET only prefills; nothing is saved).
    copy_raw = request.form.get('copy_from') if request.method == 'POST' else request.args.get('copy_from')
    copy_date = parse_form_date(copy_raw) if copy_raw else None
    source_menu = DailyMenu.query.filter_by(date=copy_date).first() if copy_date else None
    previous_menu = (
        DailyMenu.query.join(MenuItem)
        .filter(DailyMenu.date < menu_date)
        .order_by(DailyMenu.date.desc()).first()
    )
    previous_menu_date = previous_menu.date if previous_menu else None

    dishes = menu_editor_dishes(daily_menu)
    if source_menu is not None:
        seen = {d.id for d in dishes}
        for item in source_menu.items:
            if item.dish and item.dish.id not in seen:
                dishes.append(item.dish)
                seen.add(item.dish.id)
        dishes.sort(key=lambda d: (d.category, d.name_ru or ''))

    if request.method == 'POST':
        selected = []
        error = None
        for dish in dishes:
            if f'dish_{dish.id}' in request.form:
                price = parse_positive_int(request.form.get(f'price_{dish.id}'))
                if price is None:
                    error = "Price must be a positive whole number."
                    break
                selected.append((dish, price))
        if error:
            # Re-render with the submitted ticks/prices preserved, no writes.
            submitted_items = {}
            for dish in dishes:
                if f'dish_{dish.id}' in request.form:
                    submitted_items[dish.id] = MenuItem(
                        price_rub=request.form.get(f'price_{dish.id}', ''),
                        name_ru=dish.name_ru, name_en=dish.name_en or '',
                    )
            return render_template(
                template_name, daily_menu=daily_menu, dishes=dishes,
                current_items=submitted_items, categories=CATEGORIES, error=error,
                previous_menu_date=previous_menu_date,
                copy_from=copy_date.isoformat() if copy_date else '',
            )
        if daily_menu.id is None:
            db.session.add(daily_menu)
            db.session.flush()
        save_menu_selection(daily_menu, selected, menu_date)
        flash("Menu saved.")
        return redirect(url_for('dashboard'))

    prefill_menu = source_menu if source_menu is not None else daily_menu
    current_items = {item.dish_id: item for item in prefill_menu.items}
    return render_template(
        template_name, daily_menu=daily_menu, dishes=dishes,
        current_items=current_items, categories=CATEGORIES, error=None,
        previous_menu_date=previous_menu_date,
        copy_from=copy_date.isoformat() if copy_date else '',
    )

# ---------- PROTECTED ROUTES (all require login) ----------
@app.route('/')
@login_required
def dashboard():
    today_date = today()
    today_menu = DailyMenu.query.filter_by(date=today_date).first()
    today_count = len(today_menu.items) if today_menu else 0
    recent_menus = DailyMenu.query.order_by(DailyMenu.date.desc()).limit(10).all()
    # Dates that have a complex lunch with at least one item (for print links).
    complex_dates_with_items = {
        row.date for row in db.session.query(ComplexLunchMenu.date)
        .join(ComplexLunchItem)
        .distinct().all()
    }

    # Checklist completion for today
    total_active = ChecklistItem.query.filter_by(is_active=True).count()
    completed_today = DailyChecklist.query.filter_by(date=today_date, is_completed=True).count() if total_active > 0 else 0
    checklist_completion = int((completed_today / total_active) * 100) if total_active > 0 else 0
    
    # Low supplies count (insufficient)
    low_supplies_count = SupplyItem.query.filter_by(is_sufficient=False).count()
    
    # Pending manual reminders (not completed)
    pending_reminders = ManualReminder.query.filter_by(is_completed=False).count()
    
    return render_template('dashboard.html',
                         today=today_date,
                         today_count=today_count,
                         recent_menus=recent_menus,
                         complex_dates_with_items=complex_dates_with_items,
                         checklist_completion=checklist_completion,
                         low_supplies_count=low_supplies_count,
                         pending_reminders=pending_reminders)

def find_duplicate_dish(name_ru, exclude_id=None):
    """Case-insensitive name check in Python (SQLite lower() misses Cyrillic)."""
    target = name_ru.strip().casefold()
    for dish in Dish.query.all():
        if exclude_id is not None and dish.id == exclude_id:
            continue
        if (dish.name_ru or '').strip().casefold() == target:
            return dish
    return None


def validate_dish_form(form, exclude_id=None):
    """Return (values, error). Values keep the raw submitted text for re-render."""
    values = {
        'name_ru': form.get('name_ru') or '',
        'name_en': form.get('name_en') or '',
        'category': form.get('category') or '',
        'default_price': form.get('default_price') or '',
        'is_active': 'is_active' in form,
    }
    name_ru = values['name_ru'].strip()
    if not name_ru:
        return values, "Name (RU) is required."
    if values['category'] not in VALID_CATEGORIES:
        return values, "Please choose a valid category."
    price = parse_positive_int(values['default_price'])
    if price is None:
        return values, "Default price must be a positive whole number."
    if find_duplicate_dish(name_ru, exclude_id=exclude_id):
        return values, f"A dish named '{name_ru}' already exists."
    values.update(name_ru=name_ru, name_en=values['name_en'].strip(), price=price)
    return values, None


@app.route('/dishes', methods=['GET', 'POST'])
@login_required
def dishes():
    values = {'name_ru': '', 'name_en': '', 'category': '', 'default_price': '', 'is_active': True}
    error = None
    if request.method == 'POST':
        values, error = validate_dish_form(request.form)
        if error is None:
            dish = Dish(
                name_ru=values['name_ru'],
                name_en=values['name_en'],
                category=values['category'],
                default_price=values['price'],
                is_active=True
            )
            db.session.add(dish)
            db.session.commit()
            flash("Dish added.")
            return redirect(url_for('dishes'))
    all_dishes = Dish.query.order_by(Dish.category, Dish.name_ru).all()
    return render_template('dishes.html', dishes=all_dishes, categories=CATEGORIES,
                           error=error, submitted=values)

@app.route('/menu/today', methods=['GET', 'POST'])
@login_required
def edit_today_menu():
    return menu_editor_response(today(), 'edit_menu.html')

@app.route('/menu/<date>/print-main')
@login_required
def print_menu(date):
    try:
        menu_date = datetime.strptime(date, '%Y-%m-%d').date()
    except ValueError:
        return "Invalid date format. Use YYYY-MM-DD", 400
    daily_menu = DailyMenu.query.filter_by(date=menu_date).first()
    if not daily_menu:
        return f"No menu found for {date}", 404
    items_by_category = {}
    for item in daily_menu.items:
        cat = item.category
        if cat not in items_by_category:
            items_by_category[cat] = []
        items_by_category[cat].append(item)
    for cat in items_by_category:
        items_by_category[cat].sort(key=lambda x: x.name_ru or x.dish.name_ru)
    return render_template('print_main.html', date=menu_date, items_by_category=items_by_category, category_ru=CATEGORY_RU)

@app.route('/stats')
@login_required
def stats():
    from sqlalchemy import func
    dish_counts = db.session.query(
        Dish.id, Dish.name_ru, Dish.name_en, func.count(MenuItem.id).label('menu_count')
    ).outerjoin(MenuItem, Dish.id == MenuItem.dish_id).group_by(Dish.id).order_by(func.count(MenuItem.id).desc()).all()
    return render_template('stats.html', dish_counts=dish_counts)

@app.route('/dish/<int:dish_id>/price-history')
@login_required
def price_history(dish_id):
    dish = Dish.query.get_or_404(dish_id)
    history = db.session.query(MenuItem, DailyMenu).join(DailyMenu).filter(MenuItem.dish_id == dish_id).order_by(DailyMenu.date.desc()).all()
    return render_template('price_history.html', dish=dish, history=history)

# ─────────────────────────────────────────────────────────────────────────────
#  FIXED: Redirect today's complex lunch to the date‑specific editor
# ─────────────────────────────────────────────────────────────────────────────
@app.route('/complex/today', methods=['GET', 'POST'])
@login_required
def edit_complex_today():
    # Redirect to the date‑specific editor using today's date
    today_str = today().isoformat()  # YYYY-MM-DD
    return redirect(url_for('edit_complex_by_date', date=today_str))
# ─────────────────────────────────────────────────────────────────────────────

@app.route('/complex/<date>/print')
@login_required
def print_complex(date):
    try:
        menu_date = datetime.strptime(date, '%Y-%m-%d').date()
    except ValueError:
        return "Invalid date format. Use YYYY-MM-DD", 400
    complex_menu = ComplexLunchMenu.query.filter_by(date=menu_date).first()
    if not complex_menu:
        return f"No complex lunch found for {date}", 404
    items_by_category = {
        'first': complex_menu.first_courses,
        'second': complex_menu.second_courses,
        'garnish': complex_menu.garnishes,
        'salad': complex_menu.salads,
        'drink': complex_menu.drinks,
    }
    return render_template('print_complex.html', date=menu_date, items_by_category=items_by_category, fixed_price=complex_menu.fixed_price)

@app.route('/menu/<date>/edit', methods=['GET', 'POST'])
@login_required
def edit_menu_by_date(date):
    menu_date = parse_form_date(date)
    if menu_date is None:
        return "Invalid date format. Use YYYY-MM-DD", 400
    return menu_editor_response(menu_date, 'edit_menu_by_date.html')

# ---------- Bakery Inventory Routes ----------
@app.route('/bakery', methods=['GET', 'POST'])
@login_required
def bakery():
    if request.method == 'POST':
        date_str = request.form.get('date')
    else:
        date_str = request.args.get('date')
    if not date_str:
        date_str = today().isoformat()
    current_date = parse_form_date(date_str)
    if current_date is None:
        return "Invalid date format. Use YYYY-MM-DD", 400

    items = BakeryItem.query.order_by(BakeryItem.id).all()

    if request.method == 'POST':
        # Validate every quantity before writing anything: blank, text or
        # negative values are rejected (sold > bought is allowed).
        quantities = {}
        for item in items:
            bought = parse_nonnegative_int(request.form.get(f'bought_{item.id}'))
            sold = parse_nonnegative_int(request.form.get(f'sold_{item.id}'))
            if bought is None or sold is None:
                return "Quantities must be whole numbers, zero or more.", 400
            quantities[item.id] = (bought, sold)
        for item in items:
            pieces_bought, pieces_sold = quantities[item.id]
            record = DailyBakeryRecord.query.filter_by(date=current_date, item_id=item.id).first()
            if record:
                record.pieces_bought = pieces_bought
                record.pieces_sold = pieces_sold
            else:
                record = DailyBakeryRecord(
                    date=current_date,
                    item_id=item.id,
                    pieces_bought=pieces_bought,
                    pieces_sold=pieces_sold,
                    buying_price_snapshot=item.buying_price,
                    selling_price_snapshot=item.selling_price
                )
                db.session.add(record)
        db.session.commit()
        flash("Bakery saved.")
        return redirect(url_for('bakery', date=current_date.isoformat()))

    records = {r.item_id: r for r in DailyBakeryRecord.query.filter_by(date=current_date).all()}
    table_data = []
    total_buy_sum = 0
    total_sell_sum = 0
    for item in items:
        record = records.get(item.id)
        if record:
            pieces_bought = record.pieces_bought
            pieces_sold = record.pieces_sold
            # Use the prices saved with the record, not today's master prices.
            buying_price = record.buying_price_snapshot
            selling_price = record.selling_price_snapshot
        else:
            pieces_bought = 0
            pieces_sold = 0
            buying_price = item.buying_price
            selling_price = item.selling_price
        total_buy = pieces_bought * buying_price
        total_sell = pieces_sold * selling_price
        table_data.append({
            'item': item,
            'pieces_bought': pieces_bought,
            'pieces_sold': pieces_sold,
            'buying_price': buying_price,
            'selling_price': selling_price,
            'total_buy': total_buy,
            'total_sell': total_sell,
            'pieces_left': pieces_bought - pieces_sold
        })
        total_buy_sum += total_buy
        total_sell_sum += total_sell
    profit_loss = total_sell_sum - total_buy_sum

    prev_date = current_date - timedelta(days=1)
    next_date = current_date + timedelta(days=1)

    return render_template('bakery.html',
                         current_date=current_date,
                         table_data=table_data,
                         total_buy_sum=total_buy_sum,
                         total_sell_sum=total_sell_sum,
                         profit_loss=profit_loss,
                         prev_date=prev_date,
                         next_date=next_date,
                         is_admin=is_admin())

@app.route('/bakery/stats', methods=['GET'])
@login_required
def bakery_stats():
    end_date = today()
    start_date = end_date - timedelta(days=30)
    start_date_str = request.args.get('start_date')
    end_date_str = request.args.get('end_date')
    if start_date_str:
        parsed_start = parse_form_date(start_date_str)
        if parsed_start is None:
            return "Invalid start_date. Use YYYY-MM-DD.", 400
        start_date = parsed_start
    if end_date_str:
        parsed_end = parse_form_date(end_date_str)
        if parsed_end is None:
            return "Invalid end_date. Use YYYY-MM-DD.", 400
        end_date = parsed_end

    records = DailyBakeryRecord.query.filter(DailyBakeryRecord.date >= start_date,
                                              DailyBakeryRecord.date <= end_date).all()
    items = BakeryItem.query.order_by(BakeryItem.id).all()
    stats = {}
    for item in items:
        stats[item.id] = {
            'name': item.name,
            'total_bought': 0,
            'total_sold': 0,
            'total_buy_sum': 0,
            'total_sell_sum': 0,
            'days_recorded': 0
        }
    for rec in records:
        s = stats[rec.item_id]
        s['total_bought'] += rec.pieces_bought
        s['total_sold'] += rec.pieces_sold
        s['total_buy_sum'] += rec.total_buy
        s['total_sell_sum'] += rec.total_sell
        s['days_recorded'] += 1

    for item_id, s in stats.items():
        s['avg_sold_per_day'] = s['total_sold'] / s['days_recorded'] if s['days_recorded'] > 0 else 0
        s['profit'] = s['total_sell_sum'] - s['total_buy_sum']
    sorted_stats = sorted(stats.values(), key=lambda x: x['total_sold'], reverse=True)

    weekday_sales = {i: {'total_sold': 0, 'count': 0} for i in range(7)}
    for rec in records:
        dow = rec.date.weekday()
        weekday_sales[dow]['total_sold'] += rec.pieces_sold
        weekday_sales[dow]['count'] += 1
    best_day_info = None
    best_avg = -1
    for dow, data in weekday_sales.items():
        if data['count'] > 0:
            avg = data['total_sold'] / data['count']
            if avg > best_avg:
                best_avg = avg
                best_day_info = (dow, avg)
    days_ru = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
    best_day_text = f"{days_ru[best_day_info[0]]} (среднее {best_day_info[1]:.1f} шт.)" if best_day_info else "Нет данных"

    return render_template('bakery_stats.html',
                         start_date=start_date,
                         end_date=end_date,
                         stats=sorted_stats,
                         best_day=best_day_text,
                         total_days=(end_date - start_date).days + 1)

@app.route('/bakery/export')
@login_required
def bakery_export():
    import csv
    from io import StringIO
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(['Дата', 'Товар', 'Куплено (шт)', 'Цена покупки', 'Продано (шт)', 'Цена продажи', 'Итого покупка', 'Итого продажа', 'Остаток'])
    records = DailyBakeryRecord.query.order_by(DailyBakeryRecord.date, DailyBakeryRecord.item_id).all()
    for rec in records:
        item = BakeryItem.query.get(rec.item_id)
        writer.writerow([
            rec.date.isoformat(),
            item.name,
            rec.pieces_bought,
            rec.buying_price_snapshot,
            rec.pieces_sold,
            rec.selling_price_snapshot,
            rec.total_buy,
            rec.total_sell,
            rec.pieces_left
        ])
    output_bytes = output.getvalue().encode('utf-8-sig')
    response = make_response(output_bytes)
    response.headers['Content-Disposition'] = 'attachment; filename=bakery_export.csv'
    response.headers['Content-type'] = 'text/csv; charset=utf-8'
    return response

@app.route('/bakery/edit_prices', methods=['GET', 'POST'])
@login_required
def edit_bakery_prices():
    if not is_admin():
        return "Access denied. Only admin can edit master prices.", 403
    items = BakeryItem.query.order_by(BakeryItem.id).all()
    if request.method == 'POST':
        # Validate all prices before changing any of them.
        new_prices = {}
        for item in items:
            bp = parse_nonnegative_int(request.form.get(f'bp_{item.id}'))
            sp = parse_nonnegative_int(request.form.get(f'sp_{item.id}'))
            if bp is None or sp is None:
                return "Prices must be whole numbers, zero or more.", 400
            new_prices[item.id] = (bp, sp)
        for item in items:
            item.buying_price, item.selling_price = new_prices[item.id]
        db.session.commit()
        flash("Bakery prices updated.")
        return redirect(url_for('edit_bakery_prices'))
    return render_template('edit_bakery_prices.html', items=items)

@app.route('/bakery/export_day')
@login_required
def export_bakery_day():
    date_str = request.args.get('date')
    if not date_str:
        date_str = today().isoformat()
    export_date = parse_form_date(date_str)
    if export_date is None:
        return "Invalid date format. Use YYYY-MM-DD", 400

    records = DailyBakeryRecord.query.filter_by(date=export_date).all()
    items = {item.id: item for item in BakeryItem.query.all()}
    
    import csv
    from io import StringIO
    output = StringIO()
    # Use utf-8-sig to add BOM for Excel compatibility
    writer = csv.writer(output)
    writer.writerow(['Товар', 'Куплено (шт)', 'Цена покупки', 'Итого покупка', 'Продано (шт)', 'Цена продажи', 'Итого продажа', 'Остаток'])
    
    total_buy_sum = 0
    total_sell_sum = 0
    for rec in records:
        item = items.get(rec.item_id)
        if item:
            total_buy = rec.pieces_bought * rec.buying_price_snapshot
            total_sell = rec.pieces_sold * rec.selling_price_snapshot
            writer.writerow([
                item.name,
                rec.pieces_bought,
                rec.buying_price_snapshot,
                total_buy,
                rec.pieces_sold,
                rec.selling_price_snapshot,
                total_sell,
                rec.pieces_bought - rec.pieces_sold
            ])
            total_buy_sum += total_buy
            total_sell_sum += total_sell
    writer.writerow([])
    writer.writerow(['ИТОГО', '', '', total_buy_sum, '', '', total_sell_sum, ''])
    writer.writerow(['ПРИБЫЛЬ/УБЫТОК', '', '', '', '', '', '', total_sell_sum - total_buy_sum])
    
    # Convert to bytes with UTF-8 BOM
    output_bytes = output.getvalue().encode('utf-8-sig')
    
    response = make_response(output_bytes)
    response.headers['Content-Disposition'] = f'attachment; filename=bakery_{export_date.isoformat()}.csv'
    response.headers['Content-type'] = 'text/csv; charset=utf-8'
    return response

@app.route('/complex/<date>/edit', methods=['GET', 'POST'])
@login_required
def edit_complex_by_date(date):
    menu_date = parse_form_date(date)
    if menu_date is None:
        return "Invalid date format. Use YYYY-MM-DD", 400

    # Transient on GET (no row created until a valid POST saves it).
    complex_menu = get_complex_for_date(menu_date)

    # Optional copy-from prefill (GET only prefills; nothing is saved).
    copy_raw = request.form.get('copy_from') if request.method == 'POST' else request.args.get('copy_from')
    copy_date = parse_form_date(copy_raw) if copy_raw else None
    source_menu = ComplexLunchMenu.query.filter_by(date=copy_date).first() if copy_date else None
    previous_complex = (
        ComplexLunchMenu.query.join(ComplexLunchItem)
        .filter(ComplexLunchMenu.date < menu_date)
        .order_by(ComplexLunchMenu.date.desc()).first()
    )
    previous_menu_date = previous_complex.date if previous_complex else None

    # Get the regular menu for this date (to provide dropdown choices)
    daily_menu = DailyMenu.query.filter_by(date=menu_date).first()
    regular_dishes_by_category = {
        'first': [],    # SOUP
        'second': [],   # MAIN
        'garnish': [],  # GARNISH
        'salad': [],    # SALAD
        'drink': []     # DRINK
    }
    if daily_menu:
        for item in daily_menu.items:
            display_name = item.name_ru or item.dish.name_ru
            if item.category == 'SOUP':
                regular_dishes_by_category['first'].append(display_name)
            elif item.category == 'MAIN':
                regular_dishes_by_category['second'].append(display_name)
            elif item.category == 'GARNISH':
                regular_dishes_by_category['garnish'].append(display_name)
            elif item.category == 'SALAD':
                regular_dishes_by_category['salad'].append(display_name)
            elif item.category == 'DRINK':
                regular_dishes_by_category['drink'].append(display_name)
    # Remove duplicates and sort
    for cat in regular_dishes_by_category:
        regular_dishes_by_category[cat] = sorted(set(regular_dishes_by_category[cat]))

    # Current complex lunch items (or the copy-from source when prefilled).
    prefill_menu = source_menu if (request.method == 'GET' and source_menu is not None) else complex_menu
    current_items = {
        'first': [item.name_ru for item in prefill_menu.first_courses],
        'second': [item.name_ru for item in prefill_menu.second_courses],
        'garnish': [item.name_ru for item in prefill_menu.garnishes],
        'salad': [item.name_ru for item in prefill_menu.salads],
        'drink': [item.name_ru for item in prefill_menu.drinks],
    }
    display_menu = complex_menu
    if request.method == 'GET' and source_menu is not None:
        display_menu = ComplexLunchMenu(date=menu_date, fixed_price=source_menu.fixed_price)

    if request.method == 'POST':
        fixed_price = parse_positive_int(request.form.get('fixed_price'))
        if fixed_price is None:
            # Re-render with submitted selections preserved; nothing saved.
            submitted_items = {}
            for category in ['first', 'second', 'garnish', 'salad', 'drink']:
                names = [n.strip() for n in request.form.getlist(f'{category}_select') + request.form.getlist(f'{category}_custom') if n.strip()]
                submitted_items[category] = list(dict.fromkeys(names))
            error_menu = ComplexLunchMenu(
                date=menu_date,
                fixed_price=request.form.get('fixed_price') or '',
            )
            return render_template('edit_complex_by_date.html',
                                   complex_menu=error_menu,
                                   regular_dishes=regular_dishes_by_category,
                                   current_items=submitted_items,
                                   error="Fixed price must be a positive whole number.",
                                   previous_menu_date=previous_menu_date,
                                   copy_from=copy_date.isoformat() if copy_date else '')

        if complex_menu.id is None:
            db.session.add(complex_menu)
            db.session.flush()

        # Preserve any existing name_en for items kept under the same name.
        preserved_en = {}
        for item in ComplexLunchItem.query.filter_by(menu_id=complex_menu.id).all():
            preserved_en.setdefault((item.category, item.name_ru), item.name_en or '')
        # Items copied from another date keep that menu's name_en.
        if source_menu is not None:
            for item in ComplexLunchItem.query.filter_by(menu_id=source_menu.id).all():
                preserved_en.setdefault((item.category, item.name_ru), item.name_en or '')

        # Clear existing complex items
        ComplexLunchItem.query.filter_by(menu_id=complex_menu.id).delete()

        # Process each category
        for category in ['first', 'second', 'garnish', 'salad', 'drink']:
            selected_items = request.form.getlist(f'{category}_select')
            custom_items = request.form.getlist(f'{category}_custom')
            all_items = [name.strip() for name in selected_items + custom_items if name.strip()]
            unique_items = list(dict.fromkeys(all_items))
            for i, name in enumerate(unique_items):
                db.session.add(ComplexLunchItem(
                    menu_id=complex_menu.id,
                    category=category,
                    name_ru=name,
                    name_en=preserved_en.get((category, name), ''),
                    position=i
                ))

        complex_menu.fixed_price = fixed_price
        db.session.commit()
        flash("Complex lunch saved.")
        return redirect(url_for('dashboard'))

    return render_template('edit_complex_by_date.html',
                         complex_menu=display_menu,
                         regular_dishes=regular_dishes_by_category,
                         current_items=current_items,
                         error=None,
                         previous_menu_date=previous_menu_date,
                         copy_from=copy_date.isoformat() if copy_date else '')

# ---------- Supplies Routes ----------
@app.route('/supplies', methods=['GET', 'POST'])
@login_required
def supplies():
    if request.method == 'POST':
        # Toggle supply status
        try:
            supply_id = int(request.form.get('supply_id'))
        except (TypeError, ValueError):
            return "Invalid supply id.", 400
        new_status = request.form.get('is_sufficient') == 'True'
        supply = SupplyItem.query.get(supply_id)
        if supply is None:
            return "Supply not found.", 404
        supply.is_sufficient = new_status
        db.session.commit()
        flash("Supply updated.")
        return redirect(url_for('supplies'))

    supplies_list = SupplyItem.query.order_by(SupplyItem.name).all()
    return render_template('supplies.html', supplies=supplies_list)

@app.route('/supplies/add', methods=['POST'])
@login_required
def add_supply():
    name = request.form.get('name', '').strip()
    if not name:
        return "Supply name must not be empty.", 400
    new_supply = SupplyItem(name=name, is_sufficient=True)
    db.session.add(new_supply)
    db.session.commit()
    flash("Supply added.")
    return redirect(url_for('supplies'))

@app.route('/supplies/delete/<int:supply_id>', methods=['POST'])
@login_required
def delete_supply(supply_id):
    supply = SupplyItem.query.get_or_404(supply_id)
    db.session.delete(supply)
    db.session.commit()
    flash("Supply deleted.")
    return redirect(url_for('supplies'))

# ---------- Reminders Routes ----------
@app.route('/reminders', methods=['GET', 'POST'])
@login_required
def reminders():
    if request.method == 'POST':
        # Add manual reminder
        title = request.form.get('title', '').strip()
        description = request.form.get('description', '').strip()
        due_date_str = request.form.get('due_date')
        due_date = None
        if due_date_str:
            due_date = parse_form_date(due_date_str)
            if due_date is None:
                return "Invalid due date. Use YYYY-MM-DD.", 400
        if not title:
            return "Reminder title must not be empty.", 400
        reminder = ManualReminder(
            title=title,
            description=description,
            due_date=due_date,
            is_completed=False
        )
        db.session.add(reminder)
        db.session.commit()
        flash("Reminder added.")
        return redirect(url_for('reminders'))

    # Get incomplete manual reminders
    manual_reminders = ManualReminder.query.filter_by(is_completed=False).order_by(ManualReminder.due_date, ManualReminder.created_at).all()
    # Get supply-based reminders (items with insufficient)
    insufficient_supplies = SupplyItem.query.filter_by(is_sufficient=False).all()
    # Get completed reminders (optional, can be shown in a separate list)
    completed_reminders = ManualReminder.query.filter_by(is_completed=True).order_by(ManualReminder.created_at.desc()).limit(20).all()

    return render_template('reminders.html',
                         manual_reminders=manual_reminders,
                         insufficient_supplies=insufficient_supplies,
                         completed_reminders=completed_reminders)

@app.route('/reminders/complete/<int:reminder_id>', methods=['POST'])
@login_required
def complete_reminder(reminder_id):
    reminder = ManualReminder.query.get_or_404(reminder_id)
    reminder.is_completed = True
    db.session.commit()
    flash("Reminder completed.")
    return redirect(url_for('reminders'))

@app.route('/reminders/delete/<int:reminder_id>', methods=['POST'])
@login_required
def delete_reminder(reminder_id):
    reminder = ManualReminder.query.get_or_404(reminder_id)
    db.session.delete(reminder)
    db.session.commit()
    flash("Reminder deleted.")
    return redirect(url_for('reminders'))
@app.route('/dishes/<int:dish_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_dish(dish_id):
    dish = Dish.query.get_or_404(dish_id)
    if request.method == 'POST':
        values, error = validate_dish_form(request.form, exclude_id=dish.id)
        if error is not None:
            return render_template('edit_dish.html', dish=dish, categories=CATEGORIES,
                                   error=error, submitted=values)
        dish.name_ru = values['name_ru']
        dish.name_en = values['name_en']
        dish.category = values['category']
        dish.default_price = values['price']
        dish.is_active = values['is_active']
        db.session.commit()
        flash("Dish updated.")
        return redirect(url_for('dishes'))
    return render_template('edit_dish.html', dish=dish, categories=CATEGORIES, error=None)

@app.route('/dishes/<int:dish_id>/delete', methods=['POST'])
@login_required
def delete_dish(dish_id):
    dish = Dish.query.get_or_404(dish_id)
    used_in_menus = MenuItem.query.filter_by(dish_id=dish_id).first()
    if used_in_menus:
        return "Cannot delete dish because it appears in some menus. You can edit it and set 'Active' to false instead.", 400
    db.session.delete(dish)
    db.session.commit()
    flash("Dish deleted.")
    return redirect(url_for('dishes'))

with app.app_context():
    db.create_all()

if __name__ == '__main__':
    app.run(debug=False)