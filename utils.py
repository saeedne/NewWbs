from flask import Flask, has_request_context, session
import sqlite3
import os
import re
import shutil
import secrets
from datetime import datetime
import json
from functools import wraps
from numbers import Number
import jdatetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(BASE_DIR, 'time_tracker.db')
PROJECT_DB_DIR = os.path.join(BASE_DIR, 'project_databases')
UPLOAD_FOLDER = os.path.join(BASE_DIR, 'static', 'uploads')
PROJECT_UPLOAD_FOLDER = os.path.join(BASE_DIR, 'project_uploads')
PROJECT_EXPORT_FOLDER = os.path.join(BASE_DIR, 'project_exports')


def excel_add_format(workbook, properties=None):
    """Create a standard project export cell format."""
    options = {'text_wrap': True}
    options.update(properties or {})
    options.update({
        'font_name': 'B Nazanin',
        'bold': False,
        'align': 'center',
        'valign': 'vcenter',
        'border': 0,
    })
    return workbook.add_format(options)


def is_excel_money_field(name, table_name=None):
    """Recognize monetary column names for consistent number formatting."""
    normalized = str(name or '').strip().lower().replace(' ', '_')
    table = str(table_name or '').strip().lower()
    if normalized == 'amount' and table in {
        'petty_cash', 'project_wbs'
    }:
        return False
    if any(term in normalized for term in ('مبلغ', 'قیمت', 'هزینه', 'مزد', 'برآورد', 'سهم_مدیر')):
        return True
    exact = {
        'amount', 'total_amount', 'unit_price', 'price',
        'daily_wage', 'transport_cost', 'estimate_amount',
        'manager_share', 'paid_amount', 'expense_amount',
        'total_cost', 'cost_amount', 'payment_amount', 'personal_amount',
    }
    return normalized in exact or normalized.endswith((
        '_amount', '_price', '_salary', '_wage', '_cost', '_pay'
    ))


def excel_header_text(name):
    """Translate database column names into readable Persian Excel headers."""
    raw = str(name or '').strip()
    if not raw or re.search(r'[\u0600-\u06FF]', raw):
        return raw
    labels = {
        'id': 'شناسه', 'project_id': 'شناسه پروژه', 'role': 'نقش', 'permissions': 'دسترسی‌ها',
        'user_id': 'شناسه کاربر', 'username': 'نام کاربری', 'name': 'نام',
        'action': 'عملیات', 'date': 'تاریخ', 'timestamp': 'زمان ثبت',
        'created_at': 'زمان ایجاد', 'updated_at': 'زمان به‌روزرسانی',
        'details': 'جزئیات', 'petty_cash_id': 'شناسه هزینه',
        'location': 'محل مصرف', 'description': 'شرح', 'notes': 'توضیحات',
        'unit': 'واحد', 'amount': 'مقدار / مبلغ', 'unit_price': 'قیمت واحد',
        'discount': 'تخفیف', 'total_amount': 'مبلغ کل', 'source': 'منبع تأمین',
        'invoice_number': 'شماره فاکتور', 'settlement_status': 'وضعیت تسویه',
        'payer': 'پرداخت‌کننده', 'foreman_name': 'سرکارگر', 'worker_count': 'تعداد نفرات',
        'daily_wage': 'مزد روزانه', 'transport_cost': 'هزینه رفت‌وآمد',
        'receipt_image_path': 'فایل تصویر رسید', 'personal_manager_payment': 'پرداخت شخصی مدیر',
        'exclude_manager_calculation': 'عدم محاسبه سهم مدیر', 'category': 'دسته‌بندی',
        'duration': 'مدت زمان', 'materials': 'مصالح', 'material_source': 'محل تأمین',
        'wbs_code': 'کد WBS', 'wbs_coverage_percent': 'درصد پوشش WBS',
        'total_quantity': 'مقدار کل', 'weight_percent': 'وزن فعالیت (%)',
        'coverage_percent': 'درصد پیشرفت', 'manual_progress_percent': 'پیشرفت دستی (%)', 'weighted_progress': 'پیشرفت وزنی',
        'employer_name': 'نام کارفرما', 'start_date': 'تاریخ شروع بکار',
        'contract_duration_months': 'مدت قرارداد (ماه)', 'estimate_amount': 'مبلغ برآورد (ریال)',
        'receipt_path': 'فایل رسید', 'image_path': 'فایل تصویر', 'file_path': 'فایل پیوست',
    }
    if raw.lower() in labels:
        return labels[raw.lower()]
    word_labels = {
        'id': 'شناسه', 'project': 'پروژه', 'user': 'کاربر',
        'name': 'نام', 'date': 'تاریخ', 'time': 'زمان', 'created': 'ایجاد',
        'updated': 'به‌روزرسانی', 'amount': 'مبلغ', 'total': 'کل', 'price': 'قیمت',
        'description': 'شرح', 'activity': 'فعالیت', 'location': 'محل', 'notes': 'توضیحات',
        'unit': 'واحد', 'quantity': 'مقدار', 'weight': 'وزن', 'percent': 'درصد',
        'status': 'وضعیت', 'source': 'منبع', 'number': 'شماره', 'code': 'کد',
        'count': 'تعداد', 'worker': 'کارگر', 'foreman': 'سرکارگر', 'transport': 'رفت‌وآمد',
        'discount': 'تخفیف', 'invoice': 'فاکتور', 'payer': 'پرداخت‌کننده',
        'receipt': 'رسید', 'image': 'تصویر', 'path': 'مسیر', 'action': 'عملیات',
        'material': 'مصالح', 'duration': 'مدت', 'coverage': 'پوشش',
        'manager': 'مدیر', 'personal': 'شخصی', 'exclude': 'حذف از',
        'calculation': 'محاسبه', 'settlement': 'تسویه', 'category': 'دسته‌بندی',
        'employer': 'کارفرما',
        'contract': 'قرارداد', 'months': 'ماه', 'estimate': 'برآورد', 'order': 'ترتیب',
        'timestamp': 'زمان ثبت',
    }
    words = [word_labels.get(token.lower(), token) for token in re.split(r'[_\s]+', raw)]
    return ' '.join(words)


def style_xlsxwriter_worksheet(workbook, worksheet, last_row, last_column, autofit=True):
    """Set RTL direction, alternating row fill, and content-based column widths."""
    worksheet.right_to_left()
    if last_row >= 1 and last_column >= 0:
        stripe_format = workbook.add_format({'bg_color': '#F2F4F7'})
        worksheet.conditional_format(1, 0, last_row, last_column, {
            'type': 'formula',
            'criteria': '=MOD(ROW(),2)=0',
            'format': stripe_format,
        })
    if autofit:
        worksheet.autofit()


def excel_numeric_value(value):
    """Parse localized numeric text so Excel can apply its numeric format."""
    if isinstance(value, Number) and not isinstance(value, bool):
        return value
    if not isinstance(value, str):
        return None
    normalized = value.strip().translate(str.maketrans(
        '۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789'
    )).replace(',', '').replace('٬', '').replace('٫', '.').replace(' ', '')
    if not re.fullmatch(r'-?\d+(?:\.\d+)?', normalized):
        return None
    return float(normalized) if '.' in normalized else int(normalized)


def excel_date_text(value):
    """Return ISO Gregorian date text as Persian-digit Shamsi text."""
    if not isinstance(value, str):
        return value
    value = value.strip()
    iso_match = re.fullmatch(r'(\d{4})-(\d{2})-(\d{2})(.*)', value)
    if iso_match:
        try:
            year = int(iso_match.group(1))
            if year >= 1700:
                gregorian = datetime.strptime('-'.join(iso_match.group(i) for i in (1, 2, 3)), '%Y-%m-%d').date()
                date_part = jdatetime.date.fromgregorian(date=gregorian).strftime('%Y/%m/%d')
            else:
                date_part = f'{year:04d}/{int(iso_match.group(2)):02d}/{int(iso_match.group(3)):02d}'
            date_part = date_part.translate(str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹'))
            return date_part + iso_match.group(4)
        except ValueError:
            return value
    slash_match = re.fullmatch(r'(\d{4})/(\d{1,2})/(\d{1,2})(.*)', value)
    if slash_match:
        return value.translate(str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹'))
    return value


def style_openpyxl_worksheet(worksheet):
    """Apply the shared font, alignment, date, and money rules to an XLSX sheet."""
    from copy import copy
    from openpyxl.styles import Border, PatternFill

    worksheet.sheet_view.rightToLeft = True
    money_columns = set()
    for column_index in range(1, worksheet.max_column + 1):
        if is_excel_money_field(worksheet.cell(1, column_index).value):
            money_columns.add(column_index)

    stripe_fill = PatternFill(fill_type='solid', fgColor='F2F4F7')
    no_fill = PatternFill(fill_type=None)
    for row_index, row in enumerate(worksheet.iter_rows(), start=1):
        for cell in row:
            if isinstance(cell.value, str):
                cell.value = excel_date_text(cell.value)
            font = copy(cell.font)
            font.name = 'B Nazanin'
            font.bold = False
            cell.font = font
            alignment = copy(cell.alignment)
            alignment.horizontal = 'center'
            alignment.vertical = 'center'
            alignment.wrap_text = True
            cell.alignment = alignment
            cell.border = Border()
            if row_index > 1:
                cell.fill = stripe_fill if row_index % 2 == 0 else no_fill
            if cell.column in money_columns and isinstance(cell.value, Number) and not isinstance(cell.value, bool):
                cell.number_format = '#,##0'

def get_auth_db_connection():
    """Connect to the shared database containing accounts and project registry."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def get_project_db_path(project_id):
    """Return the SQLite path for a project; project 1 keeps the original DB."""
    project_id = int(project_id)
    if project_id == 1:
        return DB_FILE
    return os.path.join(PROJECT_DB_DIR, f'project_{project_id}.db')


def _database_has_installation_data(db_path):
    """Return whether the master database still contains account or project data."""
    if not os.path.isfile(db_path) or os.path.getsize(db_path) == 0:
        return False
    try:
        probe = sqlite3.connect(db_path)
        try:
            tables = {
                row[0] for row in probe.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            metadata_tables = {
                'app_settings', 'app_migrations', 'permissions', 'roles',
                'role_permissions', 'user_roles', 'user_permission_overrides',
                'active_sessions', 'user_logs',
            }
            for table in tables - metadata_tables:
                if table == 'users':
                    other_user = probe.execute(
                        "SELECT 1 FROM users WHERE username <> 'admin' LIMIT 1"
                    ).fetchone()
                    if other_user:
                        return True
                    continue
                if probe.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone():
                    return True
            return False
        finally:
            probe.close()
    except sqlite3.Error:
        # A damaged or unreadable file is not evidence of a deliberate reset.
        return True


def _clear_previous_project_uploads():
    """Clear only the known locations used for project receipt uploads."""
    for folder in (PROJECT_UPLOAD_FOLDER, UPLOAD_FOLDER):
        if os.path.islink(folder):
            os.unlink(folder)
        elif os.path.isdir(folder):
            shutil.rmtree(folder)
        elif os.path.exists(folder):
            os.remove(folder)
        os.makedirs(folder, exist_ok=True)


def get_db_connection(project_id=None):
    """Connect to the active project's isolated SQLite database."""
    if project_id is None:
        project_id = 1
        if has_request_context():
            project_id = session.get('active_project_id', 1)
    db_path = get_project_db_path(project_id)
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def list_projects():
    conn = get_auth_db_connection()
    try:
        expired = [row['deletion_token'] for row in conn.execute(
            '''SELECT deletion_token FROM projects
               WHERE deletion_token IS NOT NULL AND
               datetime(deletion_started_at) < datetime('now', '-12 hours')'''
        ).fetchall()]
        if expired:
            conn.execute(
                '''UPDATE projects SET deletion_token = NULL, deletion_started_at = NULL
                   WHERE deletion_token IS NOT NULL AND
                   datetime(deletion_started_at) < datetime('now', '-12 hours')'''
            )
            conn.commit()
        projects = conn.execute('SELECT * FROM projects ORDER BY id').fetchall()
    finally:
        conn.close()
    for token in expired:
        if token and re.fullmatch(r'[0-9a-f]{32}', token):
            shutil.rmtree(os.path.join(PROJECT_EXPORT_FOLDER, token), ignore_errors=True)
    return projects


def get_project_name(project_id):
    if not project_id:
        return None
    conn = get_auth_db_connection()
    try:
        row = conn.execute('SELECT name FROM projects WHERE id = ?', (int(project_id),)).fetchone()
        return row['name'] if row else None
    finally:
        conn.close()


def get_project_deletion_lock(project_id):
    if not project_id:
        return None
    conn = get_auth_db_connection()
    try:
        return conn.execute(
            'SELECT deletion_token, deletion_started_at FROM projects WHERE id = ?',
            (int(project_id),)
        ).fetchone()
    finally:
        conn.close()


def lock_project_for_export(project_id, token):
    conn = get_auth_db_connection()
    try:
        existing = conn.execute(
            'SELECT deletion_token FROM projects WHERE id = ?', (int(project_id),)
        ).fetchone()
        if not existing:
            return None
        old_token = existing['deletion_token']
        cursor = conn.execute(
            '''UPDATE projects SET deletion_token = ?, deletion_started_at = ?
               WHERE id = ? AND (deletion_token IS NULL OR
               datetime(deletion_started_at) < datetime('now', '-12 hours'))''',
            (token, datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S'), int(project_id))
        )
        conn.commit()
        return (old_token or '') if cursor.rowcount else False
    finally:
        conn.close()


def unlock_project(project_id, token):
    conn = get_auth_db_connection()
    try:
        conn.execute(
            '''UPDATE projects SET deletion_token = NULL, deletion_started_at = NULL
               WHERE id = ? AND deletion_token = ?''',
            (int(project_id), token)
        )
        conn.commit()
    finally:
        conn.close()


def get_user_project_id(username):
    project_ids = get_user_project_ids(username)
    return project_ids[0] if project_ids else None


def get_user_project_ids(username):
    conn = get_auth_db_connection()
    try:
        rows = conn.execute(
            'SELECT project_id FROM user_projects WHERE username = ? ORDER BY project_id',
            (username,)
        ).fetchall()
        return [row['project_id'] for row in rows]
    finally:
        conn.close()


def get_accessible_project_count(username, all_projects=False):
    """Count active project grants for the shared navigation menu."""
    conn = get_auth_db_connection()
    try:
        if all_projects:
            row = conn.execute('SELECT COUNT(*) AS count FROM projects').fetchone()
        else:
            row = conn.execute('''
                SELECT COUNT(DISTINCT p.id) AS count
                FROM projects p
                JOIN user_projects up ON up.project_id = p.id
                WHERE up.username = ?
            ''', (username,)).fetchone()
        return row['count'] if row else 0
    finally:
        conn.close()


def init_project_registry():
    """Create the shared project registry and attach legacy users to طرقبه."""
    conn = get_auth_db_connection()
    try:
        projects_table_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'projects'"
        ).fetchone() is not None
        conn.execute('''
            CREATE TABLE IF NOT EXISTS parties (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                party_type TEXT NOT NULL DEFAULT 'other' CHECK (party_type IN ('company', 'person', 'employer', 'manager_project', 'other')),
                specialties TEXT,
                national_id TEXT,
                phone TEXT,
                email TEXT,
                address TEXT,
                notes TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS app_settings (
                setting_key TEXT PRIMARY KEY,
                setting_value TEXT NOT NULL
            )
        ''')
        conn.execute(
            "INSERT OR IGNORE INTO app_settings (setting_key, setting_value) "
            "VALUES ('initial_setup_completed', '1')"
        )
        parties_sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='parties'").fetchone()[0]
        if "'manager_project'" not in parties_sql:
            party_projects_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='party_projects'"
            ).fetchone() is not None
            party_project_rows = (
                conn.execute('SELECT party_id,project_id,created_at FROM party_projects').fetchall()
                if party_projects_exists else []
            )
            conn.execute('PRAGMA foreign_keys=OFF')
            if party_projects_exists:
                conn.execute('DROP TABLE party_projects')
            conn.execute('ALTER TABLE parties RENAME TO parties_legacy_party_type')
            conn.execute("""CREATE TABLE parties (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                party_type TEXT NOT NULL DEFAULT 'other' CHECK (party_type IN ('company','person','employer','manager_project','other')),
                specialties TEXT, national_id TEXT, phone TEXT, email TEXT, address TEXT, notes TEXT,
                is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            conn.execute("""INSERT INTO parties (id,name,party_type,specialties,national_id,phone,email,address,notes,is_active,created_at,updated_at)
                SELECT id,name,party_type,specialties,national_id,phone,email,address,notes,is_active,created_at,updated_at FROM parties_legacy_party_type""")
            conn.execute('DROP TABLE parties_legacy_party_type')
            if party_projects_exists:
                conn.execute('''CREATE TABLE party_projects (
                    party_id INTEGER NOT NULL,
                    project_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (party_id, project_id),
                    FOREIGN KEY (party_id) REFERENCES parties(id) ON DELETE CASCADE,
                    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
                )''')
                conn.executemany(
                    'INSERT INTO party_projects(party_id,project_id,created_at) VALUES (?,?,?)',
                    [tuple(row) for row in party_project_rows]
                )
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_parties_national_id ON parties(national_id) WHERE national_id IS NOT NULL AND TRIM(national_id) != ''")
        conn.execute('''
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                created_at TEXT NOT NULL,
                employer_name TEXT,
                start_date TEXT,
                contract_duration_months INTEGER,
                estimate_amount REAL,
                manager_percentage REAL NOT NULL DEFAULT 10,
                deletion_token TEXT,
                deletion_started_at TEXT
            )
        ''')
        project_columns = {row['name'] for row in conn.execute('PRAGMA table_info(projects)')}
        for column_name, column_type in (
            ('employer_name', 'TEXT'),
            ('start_date', 'TEXT'),
            ('contract_duration_months', 'INTEGER'),
            ('estimate_amount', 'REAL'),
            ('manager_percentage', 'REAL NOT NULL DEFAULT 10'),
            ('deletion_token', 'TEXT'),
            ('deletion_started_at', 'TEXT'),
        ):
            if column_name not in project_columns:
                conn.execute(f'ALTER TABLE projects ADD COLUMN {column_name} {column_type}')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS party_projects (
                party_id INTEGER NOT NULL,
                project_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (party_id, project_id),
                FOREIGN KEY (party_id) REFERENCES parties(id) ON DELETE CASCADE,
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS user_projects (
                username TEXT NOT NULL,
                project_id INTEGER NOT NULL,
                PRIMARY KEY (username, project_id),
                FOREIGN KEY (username) REFERENCES users(username) ON DELETE CASCADE,
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
            )
        ''')
        project_map_info = conn.execute('PRAGMA table_info(user_projects)').fetchall()
        project_map_pk = [row['name'] for row in sorted(project_map_info, key=lambda item: item['pk']) if row['pk']]
        if project_map_pk == ['username']:
            conn.execute('ALTER TABLE user_projects RENAME TO user_projects_legacy')
            conn.execute('''
                CREATE TABLE user_projects (
                    username TEXT NOT NULL,
                    project_id INTEGER NOT NULL,
                    PRIMARY KEY (username, project_id),
                    FOREIGN KEY (username) REFERENCES users(username) ON DELETE CASCADE,
                    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
                )
            ''')
            conn.execute('''INSERT OR IGNORE INTO user_projects (username, project_id)
                             SELECT username, project_id FROM user_projects_legacy''')
            conn.execute('DROP TABLE user_projects_legacy')
        setup_state = conn.execute(
            "SELECT setting_value FROM app_settings WHERE setting_key='initial_setup_completed'"
        ).fetchone()
        fresh_setup_pending = setup_state and setup_state['setting_value'] == '0'
        # Preserve the legacy project for existing installations, but skip it
        # when the master database is fresh or has been reset.
        if not projects_table_exists and not fresh_setup_pending:
            conn.execute(
                'INSERT OR IGNORE INTO projects (id, name, created_at) VALUES (1, ?, ?)',
                ('طرقبه', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
            )
        # Former account-level admins become regular ACL users. Give those
        # existing accounts project assignments before removing the old bypass.
        conn.execute('''
            INSERT OR IGNORE INTO user_projects (username, project_id)
            SELECT u.username, p.id
            FROM users u CROSS JOIN projects p
            WHERE u.username != 'admin' AND u.role = 'admin'
              AND NOT EXISTS (
                  SELECT 1 FROM user_projects existing WHERE existing.username = u.username
              )
        ''')
        conn.execute('''
            INSERT OR IGNORE INTO user_projects (username, project_id)
            SELECT username, 1 FROM users
            WHERE username != 'admin'
              AND EXISTS (SELECT 1 FROM projects WHERE id = 1)
              AND NOT EXISTS (
                  SELECT 1 FROM user_projects existing WHERE existing.username = users.username
              )
        ''')
        conn.execute("DELETE FROM user_projects WHERE username = 'admin'")
        conn.commit()
    finally:
        conn.close()


def create_project(name, employer_name=None, start_date=None,
                   contract_duration_months=None, estimate_amount=None,
                   manager_percentage=10):
    name = (name or '').strip()
    if not name:
        raise ValueError('نام پروژه را وارد کنید.')

    conn = get_auth_db_connection()
    try:
        if conn.execute('SELECT 1 FROM projects WHERE name = ? COLLATE NOCASE', (name,)).fetchone():
            raise ValueError('پروژه‌ای با این نام از قبل وجود دارد.')
        project_id = conn.execute('SELECT COALESCE(MAX(id), 0) + 1 FROM projects').fetchone()[0]
        db_path = get_project_db_path(project_id)
        while project_id != 1 and os.path.exists(db_path):
            # An unregistered database may be a retained project or backup.
            # Leave it untouched and select the next unused project ID.
            project_id += 1
            db_path = get_project_db_path(project_id)
        init_db(db_path=db_path, seed_users=False)
        conn.execute(
            '''INSERT INTO projects
               (id, name, created_at, employer_name, start_date,
                contract_duration_months, estimate_amount, manager_percentage)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
            (project_id, name, datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
             (employer_name or '').strip() or None, start_date or None,
             contract_duration_months, estimate_amount, manager_percentage)
        )
        conn.commit()
        return project_id
    finally:
        conn.close()


def update_project(project_id, name, employer_name=None, start_date=None,
                   contract_duration_months=None, estimate_amount=None,
                   manager_percentage=10):
    name = (name or '').strip()
    if not name:
        raise ValueError('نام پروژه را وارد کنید.')
    conn = get_auth_db_connection()
    try:
        cursor = conn.execute(
            '''UPDATE projects SET name = ?, employer_name = ?, start_date = ?,
               contract_duration_months = ?, estimate_amount = ?,
               manager_percentage = ? WHERE id = ?''',
            (name, (employer_name or '').strip() or None, start_date or None,
             contract_duration_months, estimate_amount, manager_percentage, int(project_id))
        )
        if cursor.rowcount == 0:
            raise ValueError('پروژه پیدا نشد.')
        conn.commit()
    finally:
        conn.close()


def get_project_manager_percentage(project_id=None):
    """Read manager share from the project's main contract, with legacy fallback."""
    if project_id is None:
        project_id = session.get('active_project_id', 1) if has_request_context() else 1
    try:
        project_conn = get_db_connection(int(project_id))
        try:
            row = project_conn.execute('SELECT manager_percentage FROM project_contracts ORDER BY id LIMIT 1').fetchone()
            if row and row['manager_percentage'] is not None:
                return float(row['manager_percentage'])
        finally:
            project_conn.close()
    except sqlite3.Error:
        pass
    conn = get_auth_db_connection()
    try:
        row = conn.execute('SELECT manager_percentage FROM projects WHERE id=?', (int(project_id),)).fetchone()
        return float(row['manager_percentage']) if row and row['manager_percentage'] is not None else 10.0
    finally:
        conn.close()


def get_project_upload_folder(project_id=None):
    if project_id is None:
        project_id = session.get('active_project_id', 1) if has_request_context() else 1
    folder = os.path.join(PROJECT_UPLOAD_FOLDER, str(int(project_id)))
    os.makedirs(folder, exist_ok=True)
    return folder


def get_project_upload_url(filename, project_id=None):
    if project_id is None:
        project_id = session.get('active_project_id', 1) if has_request_context() else 1
    return f'/project_uploads/{int(project_id)}/{filename}'

def init_db(db_path=None, seed_users=True):
    """Initializes the database schema if it doesn't exist."""
    db_path = db_path or get_project_db_path(1)
    fresh_install = seed_users and not _database_has_installation_data(db_path)
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    # Create tables
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            password TEXT NOT NULL,
            role TEXT NOT NULL,
            permissions TEXT NOT NULL DEFAULT '{}',
            must_change_password INTEGER NOT NULL DEFAULT 0
        )
    ''')
    user_columns = {row[1] for row in cursor.execute('PRAGMA table_info(users)').fetchall()}
    if 'must_change_password' not in user_columns:
        cursor.execute('ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0')
    if seed_users:
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS app_settings (
                setting_key TEXT PRIMARY KEY,
                setting_value TEXT NOT NULL
            )
        ''')
        if fresh_install:
            cursor.execute(
                "INSERT INTO app_settings (setting_key, setting_value) VALUES ('initial_setup_completed', '0') "
                "ON CONFLICT(setting_key) DO UPDATE SET setting_value='0'"
            )
        else:
            cursor.execute(
                "INSERT OR IGNORE INTO app_settings (setting_key, setting_value) "
                "VALUES ('initial_setup_completed', '1')"
            )
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS user_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            action TEXT NOT NULL,
            details TEXT,
            timestamp TEXT NOT NULL
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS petty_cash (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            description TEXT,
            unit TEXT,
            amount INTEGER,
            unit_price REAL,
            discount TEXT,
            total_amount REAL,
            paid_amount REAL NOT NULL DEFAULT 0,
            remaining_amount REAL NOT NULL DEFAULT 0,
            location TEXT,
            notes TEXT,
            source TEXT,
            invoice_number TEXT,
            settlement_status TEXT NOT NULL,
            payer TEXT NOT NULL,
            wbs_code TEXT,
            wbs_coverage_percent REAL DEFAULT 0,
            receipt_image_path TEXT,
            timestamp TEXT NOT NULL
        )
    ''')
    
    petty_cash_columns = {row[1] for row in cursor.execute('PRAGMA table_info(petty_cash)').fetchall()}
    if 'secondary_contract_id' not in petty_cash_columns:
        cursor.execute('ALTER TABLE petty_cash ADD COLUMN secondary_contract_id INTEGER')
    if 'source_party_id' not in petty_cash_columns:
        cursor.execute('ALTER TABLE petty_cash ADD COLUMN source_party_id INTEGER')
    if 'payer_username' not in petty_cash_columns:
        cursor.execute('ALTER TABLE petty_cash ADD COLUMN payer_username TEXT')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS project_wbs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            wbs_code TEXT NOT NULL UNIQUE,
            activity TEXT NOT NULL,
            unit TEXT,
            total_quantity REAL DEFAULT 0,
            weight_percent REAL NOT NULL DEFAULT 0,
            manual_progress_percent REAL,
            notes TEXT,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    ''')

    project_wbs_columns = {row[1] for row in cursor.execute('PRAGMA table_info(project_wbs)').fetchall()}
    if 'manual_progress_percent' not in project_wbs_columns:
        cursor.execute('ALTER TABLE project_wbs ADD COLUMN manual_progress_percent REAL')

    # Multiple WBS links for a single petty cash expense. Legacy columns on
    # petty_cash remain in place for older reports and integrations.
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS petty_cash_wbs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            petty_cash_id INTEGER NOT NULL,
            wbs_code TEXT NOT NULL,
            wbs_coverage_percent REAL NOT NULL DEFAULT 0,
            UNIQUE(petty_cash_id, wbs_code)
        )
    ''')
    petty_wbs_columns = {
        row[1] for row in cursor.execute('PRAGMA table_info(petty_cash_wbs)').fetchall()
    }
    if 'petty_cash_id' not in petty_wbs_columns:
        cursor.execute('ALTER TABLE petty_cash_wbs ADD COLUMN petty_cash_id INTEGER')
    if 'wbs_code' not in petty_wbs_columns:
        cursor.execute('ALTER TABLE petty_cash_wbs ADD COLUMN wbs_code TEXT')
    if 'wbs_coverage_percent' not in petty_wbs_columns:
        cursor.execute('ALTER TABLE petty_cash_wbs ADD COLUMN wbs_coverage_percent REAL NOT NULL DEFAULT 0')

    # Backfill existing single-WBS expenses once; INSERT OR IGNORE makes
    # startup safe when the application is restarted.
    cursor.execute('''
        INSERT OR IGNORE INTO petty_cash_wbs
            (petty_cash_id, wbs_code, wbs_coverage_percent)
        SELECT id, wbs_code, COALESCE(wbs_coverage_percent, 0)
        FROM petty_cash
        WHERE wbs_code IS NOT NULL AND TRIM(wbs_code) != ''
    ''')

    # Keep linked expenses in sync when project WBS codes are renamed or
    # normalized by the existing WBS management routes.
    cursor.execute('''
        CREATE TRIGGER IF NOT EXISTS sync_petty_cash_wbs_code
        AFTER UPDATE OF wbs_code ON project_wbs
        WHEN OLD.wbs_code != NEW.wbs_code
        BEGIN
            UPDATE petty_cash_wbs SET wbs_code = NEW.wbs_code
            WHERE wbs_code = OLD.wbs_code;
        END
    ''')
    cursor.execute('''
        CREATE TRIGGER IF NOT EXISTS delete_petty_cash_wbs_links
        AFTER DELETE ON project_wbs
        BEGIN
            DELETE FROM petty_cash_wbs WHERE wbs_code = OLD.wbs_code;
        END
    ''')
    
    # Create daily_workers table with new columns
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS daily_workers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            foreman_name TEXT NOT NULL,
            worker_count INTEGER NOT NULL,
            daily_wage TEXT NOT NULL,
            transport_cost INTEGER NOT NULL,
            total_amount INTEGER NOT NULL,
            location TEXT,
            timestamp TEXT NOT NULL,
            notes TEXT,
            receipt_image_path TEXT,
            wbs_code TEXT
        )
    ''')
    daily_columns = {row[1] for row in cursor.execute('PRAGMA table_info(daily_workers)').fetchall()}
    if 'wbs_code' not in daily_columns:
        cursor.execute('ALTER TABLE daily_workers ADD COLUMN wbs_code TEXT')
    
    # Main contract records live in the selected project's database.
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS project_contracts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contract_no TEXT UNIQUE,
            contract_type TEXT NOT NULL CHECK (contract_type IN ('lump_sum', 'unit_price', 'cost_plus', 'unspecified')),
            employer_party_id INTEGER,
            manager_party_id INTEGER,
            employer_name TEXT,
            subject TEXT NOT NULL,
            amount REAL,
            estimate_amount REAL,
            contract_duration_months INTEGER,
            manager_percentage REAL,
            start_date TEXT,
            end_date TEXT,
            payment_terms TEXT,
            retention_percent REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'active', 'suspended', 'completed')),
            notes TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    ''')
    # Extend existing databases without discarding contract records.
    contract_columns = {row[1] for row in cursor.execute('PRAGMA table_info(project_contracts)').fetchall()}
    for column, definition in (('estimate_amount', 'REAL'), ('contract_duration_months', 'INTEGER'), ('manager_percentage', 'REAL'), ('manager_party_id', 'INTEGER')):
        if column not in contract_columns:
            cursor.execute(f'ALTER TABLE project_contracts ADD COLUMN {column} {definition}')
    contract_sql = cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='project_contracts'").fetchone()[0]
    if "'unspecified'" not in contract_sql:
        cursor.execute('ALTER TABLE project_contracts RENAME TO project_contracts_legacy_schema')
        cursor.execute("""CREATE TABLE project_contracts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, contract_no TEXT UNIQUE,
            contract_type TEXT NOT NULL CHECK (contract_type IN ('lump_sum','unit_price','cost_plus','unspecified')),
            employer_party_id INTEGER, manager_party_id INTEGER, employer_name TEXT, subject TEXT NOT NULL, amount REAL,
            estimate_amount REAL, contract_duration_months INTEGER, manager_percentage REAL,
            start_date TEXT, end_date TEXT, payment_terms TEXT, retention_percent REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','active','suspended','completed')),
            notes TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        cursor.execute("""INSERT INTO project_contracts (id,contract_no,contract_type,employer_party_id,manager_party_id,employer_name,subject,amount,estimate_amount,contract_duration_months,manager_percentage,start_date,end_date,payment_terms,retention_percent,status,notes,created_at,updated_at)
            SELECT id,contract_no,contract_type,employer_party_id,manager_party_id,employer_name,subject,amount,estimate_amount,contract_duration_months,manager_percentage,start_date,end_date,payment_terms,retention_percent,status,notes,created_at,updated_at FROM project_contracts_legacy_schema""")
        cursor.execute('DROP TABLE project_contracts_legacy_schema')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_project_contracts_status ON project_contracts(status)')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS secondary_contracts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contract_no TEXT UNIQUE,
            category TEXT NOT NULL CHECK (category IN ('design', 'subcontract', 'supply', 'other')),
            contract_type TEXT NOT NULL CHECK (contract_type IN ('lump_sum', 'unit_price', 'cost_plus')),
            party_id INTEGER,
            party_name TEXT NOT NULL,
            subject TEXT NOT NULL,
            scope TEXT,
            amount REAL,
            start_date TEXT,
            end_date TEXT,
            payment_terms TEXT,
            retention_percent REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'active', 'suspended', 'completed', 'cancelled')),
            notes TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    ''')
    secondary_contract_columns = {
        row['name'] for row in cursor.execute('PRAGMA table_info(secondary_contracts)').fetchall()
    }
    if 'contract_duration_months' not in secondary_contract_columns:
        cursor.execute('ALTER TABLE secondary_contracts ADD COLUMN contract_duration_months INTEGER')
    if 'contract_duration_days' not in secondary_contract_columns:
        cursor.execute('ALTER TABLE secondary_contracts ADD COLUMN contract_duration_days INTEGER')
    if 'manager_percentage' not in secondary_contract_columns:
        cursor.execute('ALTER TABLE secondary_contracts ADD COLUMN manager_percentage REAL')
    for column_name, column_type in (
        ('viewer_code', 'TEXT'),
        ('viewer_username', 'TEXT'),
        ('viewer_password', 'TEXT'),
        ('party_approved_at', 'TEXT'),
        ('party_approved_by', 'TEXT'),
        ('remaining_contract_amount', 'REAL NOT NULL DEFAULT 0'),
    ):
        if column_name not in secondary_contract_columns:
            cursor.execute(f'ALTER TABLE secondary_contracts ADD COLUMN {column_name} {column_type}')
    for contract_row in cursor.execute(
        """SELECT id FROM secondary_contracts
        WHERE viewer_code IS NULL
            OR viewer_code NOT GLOB '[0-9][0-9][0-9][0-9]'"""
    ).fetchall():
        viewer_code = str(secrets.randbelow(9000) + 1000)
        while cursor.execute(
            'SELECT 1 FROM secondary_contracts WHERE viewer_code=?',
            (viewer_code,)
        ).fetchone():
            viewer_code = str(secrets.randbelow(9000) + 1000)
        cursor.execute(
            'UPDATE secondary_contracts SET viewer_code=? WHERE id=?',
            (viewer_code, contract_row['id'])
        )
        cursor.execute('''
            UPDATE secondary_contracts
            SET remaining_contract_amount = COALESCE(amount, 0) - COALESCE((
                SELECT SUM(pc.total_amount) FROM petty_cash pc
                WHERE pc.secondary_contract_id = secondary_contracts.id
                AND COALESCE(pc.description, '') != '$$دستمزد مدیر'
            ), 0)
        ''')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_secondary_contracts_status ON secondary_contracts(status)')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS secondary_contract_wbs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contract_id INTEGER NOT NULL,
            wbs_code TEXT NOT NULL,
            UNIQUE (contract_id, wbs_code)
        )
    ''')

    contract_wbs_columns = {row[1] for row in cursor.execute('PRAGMA table_info(secondary_contract_wbs)').fetchall()}
    if 'allocation_percent' not in contract_wbs_columns:
        cursor.execute('ALTER TABLE secondary_contract_wbs ADD COLUMN allocation_percent REAL')
    for column in ('contract_quantity', 'unit_price', 'line_amount'):
        if column not in contract_wbs_columns:
            cursor.execute(f'ALTER TABLE secondary_contract_wbs ADD COLUMN {column} REAL')
    cursor.execute('''
        CREATE TRIGGER IF NOT EXISTS sync_secondary_contract_wbs_code
        AFTER UPDATE OF wbs_code ON project_wbs
        WHEN OLD.wbs_code != NEW.wbs_code
        BEGIN
            UPDATE secondary_contract_wbs SET wbs_code = NEW.wbs_code WHERE wbs_code = OLD.wbs_code;
        END
    ''')

    # The estimate is an independent takeoff register; it has no WBS links.
    cursor.execute('DROP TRIGGER IF EXISTS sync_delivery_wbs_code')
    cursor.execute('DROP TRIGGER IF EXISTS detach_delivery_wbs_links')
    cursor.executescript('''
        CREATE TABLE IF NOT EXISTS estimate_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            version_no TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'active', 'archived')),
            effective_date TEXT,
            notes TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS estimate_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            version_id INTEGER NOT NULL,
            item_code TEXT,
            description TEXT NOT NULL,
            unit TEXT,
            quantity TEXT NOT NULL DEFAULT '0.00',
            unit_price TEXT NOT NULL DEFAULT '0.00',
            notes TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_estimate_items_version ON estimate_items(version_id, id);
        CREATE TABLE IF NOT EXISTS secondary_contract_estimate_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contract_id INTEGER NOT NULL,
            estimate_item_id INTEGER NOT NULL,
            required_quantity REAL NOT NULL,
            UNIQUE (contract_id, estimate_item_id)
        );
        CREATE TABLE IF NOT EXISTS activity_plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            wbs_code TEXT UNIQUE,
            former_wbs_code TEXT,
            planned_start TEXT,
            planned_end TEXT,
            status TEXT NOT NULL DEFAULT 'planned' CHECK (status IN ('planned', 'in_progress', 'blocked', 'completed')),
            notes TEXT,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS plan_resources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            wbs_code TEXT,
            former_wbs_code TEXT,
            resource_type TEXT NOT NULL CHECK (resource_type IN ('material', 'labor', 'equipment', 'service', 'other')),
            resource_name TEXT NOT NULL,
            unit TEXT,
            quantity REAL NOT NULL DEFAULT 0,
            unit_price REAL NOT NULL DEFAULT 0,
            notes TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_plan_resources_wbs ON plan_resources(wbs_code);
        CREATE TABLE IF NOT EXISTS execution_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            wbs_code TEXT,
            former_wbs_code TEXT,
            actual_date TEXT NOT NULL,
            executor_type TEXT NOT NULL CHECK (executor_type IN ('manual', 'party', 'secondary_contract', 'daily_worker')),
            executor_name TEXT NOT NULL,
            party_id INTEGER,
            secondary_contract_id INTEGER,
            description TEXT NOT NULL,
            quantity REAL NOT NULL,
            unit TEXT,
            unit_price REAL NOT NULL DEFAULT 0,
            amount REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'reported' CHECK (status IN ('reported', 'approved', 'rejected')),
            notes TEXT,
            created_by TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_execution_wbs_date ON execution_records(wbs_code, actual_date);
        CREATE TABLE IF NOT EXISTS project_costs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cost_date TEXT NOT NULL,
            wbs_code TEXT,
            former_wbs_code TEXT,
            cost_type TEXT NOT NULL CHECK (cost_type IN ('material', 'labor', 'equipment', 'service', 'other')),
            description TEXT NOT NULL,
            party_id INTEGER,
            party_name TEXT,
            secondary_contract_id INTEGER,
            amount REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'incurred' CHECK (status IN ('planned', 'committed', 'incurred', 'paid')),
            notes TEXT,
            created_by TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_project_costs_wbs_date ON project_costs(wbs_code, cost_date);
        CREATE TABLE IF NOT EXISTS contract_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            secondary_contract_id INTEGER NOT NULL,
            payment_date TEXT NOT NULL,
            wbs_code TEXT,
            former_wbs_code TEXT,
            amount REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'paid' CHECK (status IN ('planned', 'paid')),
            reference_no TEXT,
            notes TEXT,
            created_by TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_contract_payments_contract ON contract_payments(secondary_contract_id, status);
        CREATE TRIGGER sync_delivery_wbs_code
        AFTER UPDATE OF wbs_code ON project_wbs WHEN OLD.wbs_code != NEW.wbs_code
        BEGIN
            UPDATE activity_plans SET wbs_code=NEW.wbs_code WHERE wbs_code=OLD.wbs_code;
            UPDATE plan_resources SET wbs_code=NEW.wbs_code WHERE wbs_code=OLD.wbs_code;
            UPDATE execution_records SET wbs_code=NEW.wbs_code WHERE wbs_code=OLD.wbs_code;
            UPDATE project_costs SET wbs_code=NEW.wbs_code WHERE wbs_code=OLD.wbs_code;
            UPDATE contract_payments SET wbs_code=NEW.wbs_code WHERE wbs_code=OLD.wbs_code;
        END;
        CREATE TRIGGER detach_delivery_wbs_links
        AFTER DELETE ON project_wbs
        BEGIN
            UPDATE activity_plans SET former_wbs_code=OLD.wbs_code, wbs_code=NULL WHERE wbs_code=OLD.wbs_code;
            UPDATE plan_resources SET former_wbs_code=OLD.wbs_code, wbs_code=NULL WHERE wbs_code=OLD.wbs_code;
            UPDATE execution_records SET former_wbs_code=OLD.wbs_code, wbs_code=NULL WHERE wbs_code=OLD.wbs_code;
            UPDATE project_costs SET former_wbs_code=OLD.wbs_code, wbs_code=NULL WHERE wbs_code=OLD.wbs_code;
            UPDATE contract_payments SET former_wbs_code=OLD.wbs_code, wbs_code=NULL WHERE wbs_code=OLD.wbs_code;
        END;
    ''')

    estimate_item_columns = {row['name'] for row in cursor.execute('PRAGMA table_info(estimate_items)').fetchall()}
    if any(column in estimate_item_columns for column in ('wbs_code', 'former_wbs_code', 'resource_type', 'waste_percent', 'supplier_party_id')):
        cursor.execute('''
            CREATE TABLE estimate_items_rebuilt (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version_id INTEGER NOT NULL,
                item_code TEXT,
                description TEXT NOT NULL,
                quantity TEXT NOT NULL DEFAULT '0.00',
                unit TEXT,
                unit_price TEXT NOT NULL DEFAULT '0.00',
                notes TEXT,
                created_at TEXT NOT NULL
            )
        ''')
        cursor.execute('''
            INSERT INTO estimate_items_rebuilt (id,version_id,item_code,description,quantity,unit,unit_price,notes,created_at)
            SELECT id,version_id,item_code,description,quantity,unit,unit_price,notes,created_at
            FROM estimate_items
        ''')
        cursor.execute('DROP TABLE estimate_items')
        cursor.execute('ALTER TABLE estimate_items_rebuilt RENAME TO estimate_items')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_estimate_items_version ON estimate_items(version_id, id)')

    # SQLite REAL uses binary floating point. Store estimate decimals as fixed-scale text.
    estimate_columns = {row['name']: row for row in cursor.execute('PRAGMA table_info(estimate_items)').fetchall()}
    if estimate_columns.get('quantity') and 'REAL' in str(estimate_columns['quantity']['type']).upper() or estimate_columns.get('unit_price') and 'REAL' in str(estimate_columns['unit_price']['type']).upper():
        cursor.execute('''CREATE TABLE estimate_items_exact (
            id INTEGER PRIMARY KEY AUTOINCREMENT, version_id INTEGER NOT NULL, item_code TEXT,
            description TEXT NOT NULL, quantity TEXT NOT NULL DEFAULT '0.00', unit TEXT,
            unit_price TEXT NOT NULL DEFAULT '0.00', notes TEXT, created_at TEXT NOT NULL)''')
        cursor.execute('''INSERT INTO estimate_items_exact
            (id,version_id,item_code,description,quantity,unit,unit_price,notes,created_at)
            SELECT id,version_id,item_code,description,printf('%.2f',ROUND(CAST(quantity AS REAL),2)),unit,
                   printf('%.2f',ROUND(CAST(unit_price AS REAL),2)),notes,created_at FROM estimate_items''')
        cursor.execute('DROP TABLE estimate_items')
        cursor.execute('ALTER TABLE estimate_items_exact RENAME TO estimate_items')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_estimate_items_version ON estimate_items(version_id, id)')

    # Update existing tables
    try:
        cursor.execute("SELECT name FROM users LIMIT 1")
    except sqlite3.OperationalError:
        cursor.execute("ALTER TABLE users ADD COLUMN name TEXT")
        cursor.execute("UPDATE users SET name = username WHERE name IS NULL")




    try:
        cursor.execute("PRAGMA table_info(petty_cash)")
        columns = [col[1] for col in cursor.fetchall()]
        if 'receipt_image' in columns:
            cursor.execute("ALTER TABLE petty_cash RENAME COLUMN receipt_image TO receipt_image_path")
            cursor.execute("ALTER TABLE petty_cash ADD COLUMN receipt_image_path TEXT")
    except sqlite3.OperationalError:
        pass

    # Migrate each legacy petty_cash column independently. A failure in one
    # older migration must not silently prevent later columns from being added.
    petty_migrations = (
        ('wbs_code', 'TEXT'),
        ('wbs_coverage_percent', 'REAL DEFAULT 0'),
        ('personal_manager_payment', 'INTEGER DEFAULT 0'),
        ('exclude_manager_calculation', 'INTEGER DEFAULT 0'),
        ('paid_amount', 'REAL NOT NULL DEFAULT 0'),
        ('remaining_amount', 'REAL NOT NULL DEFAULT 0'),
    )
    petty_columns = {row[1] for row in cursor.execute('PRAGMA table_info(petty_cash)').fetchall()}
    for column_name, column_definition in petty_migrations:
        if column_name not in petty_columns:
            cursor.execute(
                f'ALTER TABLE petty_cash ADD COLUMN {column_name} {column_definition}'
            )
            petty_columns.add(column_name)
    
    conn.commit()
    conn.close()

    if not seed_users:
        return

    # Create admin user if not exists
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        admin_exists = conn.execute("SELECT 1 FROM users WHERE username = 'admin'").fetchone()
        if not admin_exists:
            from werkzeug.security import generate_password_hash
            # initial_password = os.environ.get('INITIAL_ADMIN_PASSWORD') or secrets.token_urlsafe(18)
            # if not os.environ.get('INITIAL_ADMIN_PASSWORD'):
            #     print(f"رمز اولیه مدیر ساخته شد: {initial_password}")
            #     print('این رمز فقط در اولین ساخت کاربر مدیر نمایش داده می‌شود؛ پس از ورود آن را تغییر دهید.')
            initial_password = '123456'
            # print('رمز اولیه مدیر: 123456 — پس از ورود آن را تغییر دهید.')
            hashed_password = generate_password_hash(initial_password)
            permissions = {
                                'petty_cash': True, 'petty_cash_reports': True,
                'daily_worker': True, 'daily_worker_reports': True,
            }
            conn.execute('''
                INSERT INTO users (username, name, password, role, permissions, must_change_password)
                VALUES (?, ?, ?, ?, ?, 1)
            ''', ('admin', 'مدیر سیستم', hashed_password, 'admin', json.dumps(permissions)))
            conn.commit()
        elif fresh_install:
            conn.execute("UPDATE users SET must_change_password=1 WHERE username='admin'")
            conn.commit()
        
        # Update admin permissions to include new pages
        admin_permissions_str = conn.execute("SELECT permissions FROM users WHERE username = 'admin'").fetchone()[0]
        admin_permissions = json.loads(admin_permissions_str)
        admin_permissions.update({
            'daily_worker': True,
            'daily_worker_reports': True,
            'admin_dashboard': True,
            'dashboard': True,
        })
        conn.execute("UPDATE users SET permissions = ? WHERE username = 'admin'", (json.dumps(admin_permissions),))
        conn.commit()

        # Update permissions for existing users
        user_permissions_str = conn.execute("SELECT permissions FROM users WHERE role = 'user'").fetchone()[0]
        user_permissions = json.loads(user_permissions_str)
        legacy_changed = False
        if 'daily_worker' not in user_permissions:
            user_permissions.update({
                'daily_worker': False,
                'daily_worker_reports': False,
                'admin_dashboard': False,
                'dashboard': False,
            })
            legacy_changed = True
        changed = False
        for permission_name in ('project_wbs', 'project_progress'):
            if permission_name not in user_permissions:
                user_permissions[permission_name] = False
                changed = True
        if changed or legacy_changed:
            conn.execute("UPDATE users SET permissions = ? WHERE role = 'user'", (json.dumps(user_permissions),))
            conn.commit()
    except Exception as e:
        print(f"Error during initial setup or permission update: {e}")
    finally:
        conn.close()

    if fresh_install:
        _clear_previous_project_uploads()


def init_registered_project_databases():
    """Apply schema migrations to existing databases for every registered project."""
    conn = get_auth_db_connection()
    try:
        project_ids = [row['id'] for row in conn.execute('SELECT id FROM projects').fetchall()]
    finally:
        conn.close()

    for project_id in project_ids:
        db_path = get_project_db_path(project_id)
        # Avoid creating an empty database when a registered project's file is missing.
        if project_id != 1 and not os.path.isfile(db_path):
            continue
        init_db(db_path=db_path, seed_users=False)
        existing_conn = get_db_connection(project_id)
        try:
            has_project_contract = existing_conn.execute('SELECT 1 FROM project_contracts LIMIT 1').fetchone() is not None
        finally:
            existing_conn.close()
        master = get_auth_db_connection()
        try:
            legacy = master.execute('SELECT * FROM projects WHERE id=?', (project_id,)).fetchone()
            party_id = None
            if legacy and legacy['employer_name'] and legacy['employer_name'].strip() and not has_project_contract:
                party = master.execute('SELECT id FROM parties WHERE name=? COLLATE NOCASE ORDER BY id LIMIT 1', (legacy['employer_name'].strip(),)).fetchone()
                if party:
                    party_id = party['id']
                else:
                    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    cur = master.execute("INSERT INTO parties (name,party_type,is_active,created_at,updated_at) VALUES (?,'other',1,?,?)", (legacy['employer_name'].strip(), now, now))
                    party_id = cur.lastrowid
                    master.commit()
        finally:
            master.close()
        project_conn = get_db_connection(project_id)
        try:
            contract = project_conn.execute('SELECT * FROM project_contracts ORDER BY id LIMIT 1').fetchone()
            if legacy:
                duration, start = legacy['contract_duration_months'], legacy['start_date']
                end = None
                if start and duration:
                    try:
                        start_day = datetime.strptime(start[:10], '%Y-%m-%d').date()
                        month_index = start_day.year * 12 + start_day.month - 1 + int(duration)
                        year, month0 = divmod(month_index, 12); month = month0 + 1
                        import calendar
                        end = datetime(year, month, min(start_day.day, calendar.monthrange(year, month)[1])).strftime('%Y-%m-%d')
                    except (TypeError, ValueError):
                        pass
                now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                if not contract:
                    project_conn.execute("""INSERT INTO project_contracts (contract_type,employer_party_id,employer_name,subject,estimate_amount,contract_duration_months,manager_percentage,start_date,end_date,status,notes,created_at,updated_at)
                        VALUES ('unspecified',?,?,?,?,?,?,?,?,'active',?,?,?)""", (party_id, legacy['employer_name'], legacy['name'], legacy['estimate_amount'], duration, legacy['manager_percentage'], start, end, 'منتقل‌شده از اطلاعات قدیمی پروژه؛ نوع و جزئیات قرارداد تکمیل شود.', now, now))
                else:
                    project_conn.execute("""UPDATE project_contracts SET employer_name=COALESCE(employer_name,?), subject=COALESCE(NULLIF(subject,''),?), estimate_amount=COALESCE(estimate_amount,?), contract_duration_months=COALESCE(contract_duration_months,?), manager_percentage=COALESCE(manager_percentage,?), start_date=COALESCE(start_date,?), end_date=COALESCE(end_date,?) WHERE id=?""", (legacy['employer_name'], legacy['name'], legacy['estimate_amount'], duration, legacy['manager_percentage'], start, end, contract['id']))
                project_conn.commit()
                current_contract = project_conn.execute('SELECT employer_party_id FROM project_contracts ORDER BY id LIMIT 1').fetchone()
                if current_contract and current_contract['employer_party_id']:
                    master = get_auth_db_connection()
                    try:
                        master.execute("UPDATE parties SET party_type='employer' WHERE id=?", (current_contract['employer_party_id'],))
                        master.execute('INSERT OR IGNORE INTO party_projects (party_id,project_id,created_at) VALUES (?,?,?)', (current_contract['employer_party_id'], project_id, datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
                        master.commit()
                    finally:
                        master.close()
        finally:
            project_conn.close()

def log_action(username, action, details=""):
    """Logs user actions to the user_logs table."""
    conn = get_db_connection()
    try:
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        conn.execute('INSERT INTO user_logs (username, action, details, timestamp) VALUES (?, ?, ?, ?)',
                     (username, action, details, timestamp))
        conn.commit()
    except Exception as e:
        print(f"Error logging action: {e}")
        conn.rollback()
    finally:
        conn.close()

def shamsi_to_miladi(shamsi_date_str):
    """Converts a Shamsi date string to a Gregorian datetime object."""
    try:
        shamsi_date_str_en = shamsi_date_str.translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹', '0123456789'))
        j_date_parts = shamsi_date_str_en.split('/')
        j_date = jdatetime.date(int(j_date_parts[0]), int(j_date_parts[1]), int(j_date_parts[2]))
        g_date = j_date.togregorian()
        return g_date
    except (ValueError, IndexError):
        raise ValueError("Invalid Shamsi date format")

