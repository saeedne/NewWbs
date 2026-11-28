from flask import render_template, request, redirect, url_for, session, flash, jsonify, send_file, abort, g
import sqlite3
import json
import os
import re
import shutil
import uuid
import zipfile
import hashlib
from urllib.parse import quote, unquote, urlsplit
from itertools import chain
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from datetime import datetime, timedelta
import jdatetime
import utils


SESSION_IDLE_TIMEOUT = timedelta(minutes=10)
MAX_CONCURRENT_SESSIONS = 2
LOGIN_SESSION_KEY = '_login_session_id'


def _timestamp(value=None):
    return (value or datetime.utcnow()).strftime('%Y-%m-%d %H:%M:%S')


def _create_login_session(username, replacing_session_id=None):
    """Create a tracked login session, keeping the per-user limit atomic."""
    conn = utils.get_auth_db_connection()
    try:
        conn.execute('BEGIN IMMEDIATE')
        now = datetime.utcnow()
        now_text = _timestamp(now)
        cutoff = _timestamp(now - SESSION_IDLE_TIMEOUT)
        conn.execute('DELETE FROM active_sessions WHERE last_activity_at <= ?', (cutoff,))
        active_count = conn.execute(
            '''SELECT COUNT(*) FROM active_sessions
               WHERE username = ? AND session_id != COALESCE(?, '')''',
            (username, replacing_session_id)
        ).fetchone()[0]
        if active_count >= MAX_CONCURRENT_SESSIONS:
            conn.commit()
            return None

        if replacing_session_id:
            conn.execute('DELETE FROM active_sessions WHERE session_id = ?', (replacing_session_id,))
        session_id = uuid.uuid4().hex
        conn.execute(
            '''INSERT INTO active_sessions (session_id, username, created_at, last_activity_at)
               VALUES (?, ?, ?, ?)''',
            (session_id, username, now_text, now_text)
        )
        conn.commit()
        return session_id
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _touch_login_session(username, session_id):
    if not username or not session_id:
        return False
    now = datetime.utcnow()
    conn = utils.get_auth_db_connection()
    try:
        updated = conn.execute(
            '''UPDATE active_sessions SET last_activity_at = ?
               WHERE session_id = ? AND username = ? AND last_activity_at > ?''',
            (_timestamp(now), session_id, username, _timestamp(now - SESSION_IDLE_TIMEOUT))
        ).rowcount
        if not updated:
            conn.execute('DELETE FROM active_sessions WHERE session_id = ?', (session_id,))
        conn.commit()
        return updated == 1
    finally:
        conn.close()


def _revoke_login_session(session_id):
    if not session_id:
        return
    conn = utils.get_auth_db_connection()
    try:
        conn.execute('DELETE FROM active_sessions WHERE session_id = ?', (session_id,))
        conn.commit()
    finally:
        conn.close()


def _clear_login_session():
    _revoke_login_session(session.get(LOGIN_SESSION_KEY))
    session.clear()


PERMISSION_GROUPS = [
    ('داشبورد', [('dashboard.view', 'مشاهده داشبورد'), ('admin_dashboard.view', 'مشاهده پنل مدیریت')]),
    ('ثبت هزینه', [('petty_cash.view', 'مشاهده ثبت هزینه'), ('petty_cash.create', 'ثبت هزینه'), ('petty_cash.autocomplete', 'مشاهده پیشنهادهای ورودی هزینه'), ('petty_cash.payer', 'نمایش کاربر در فهرست پرداخت‌کننده')]),
    ('گزارش هزینه', [('petty_cash_reports.view', 'مشاهده گزارش هزینه'), ('petty_cash_reports.manager_financials.view', 'مشاهده اطلاعات مالی مدیر'), ('petty_cash_records.edit', 'ویرایش هزینه'), ('petty_cash_records.delete', 'حذف هزینه'), ('petty_cash_reports.export', 'خروجی گزارش هزینه'), ('petty_cash.receipt.view', 'مشاهده فایل رسید')]),
    ('ثبت روزمزد', [('daily_workers.view', 'مشاهده ثبت روزمزد'), ('daily_workers.create', 'ثبت روزمزد'), ('daily_workers.autocomplete', 'مشاهده پیشنهادهای ورودی روزمزد')]),
    ('گزارش روزمزد', [('daily_worker_reports.view', 'مشاهده گزارش روزمزد'), ('daily_worker_records.edit', 'ویرایش رکورد روزمزد'), ('daily_worker_records.delete', 'حذف رکورد روزمزد'), ('daily_worker_reports.export', 'خروجی گزارش روزمزد')]),
    ('ساختار شکست WBS', [('project_wbs.view', 'مشاهده WBS'), ('project_wbs.create', 'افزودن آیتم WBS'), ('project_wbs.edit', 'ویرایش آیتم‌های WBS'), ('project_wbs.delete', 'حذف آیتم‌های WBS'), ('project_wbs.import', 'ورود WBS از اکسل'), ('project_wbs.export', 'خروجی WBS فعلی'), ('project_wbs.template', 'دانلود فایل نمونه WBS')]),
    ('پیشرفت فیزیکی', [('project_progress.view', 'مشاهده پیشرفت فیزیکی'), ('project_progress.update', 'ثبت یا ویرایش پیشرفت'), ('project_progress.export', 'خروجی پیشرفت فیزیکی')]),
    ('مدیریت کاربران', [('users.view', 'مشاهده کاربران'), ('users.create', 'افزودن کاربر'), ('users.edit', 'ویرایش کاربر و رمز'), ('users.delete', 'حذف کاربر'), ('users.assign_roles', 'تخصیص نقش به کاربر'), ('users.logs.view', 'مشاهده گزارش فعالیت کاربران')]),
    ('مدیریت نقش‌ها', [('roles.manage', 'ساخت، ویرایش و حذف نقش و مجوزها')]),
    ('مدیریت پروژه‌ها', [('projects.select', 'انتخاب پروژه'), ('projects.create', 'ساخت پروژه'), ('projects.edit', 'ویرایش پروژه'), ('projects.export', 'تهیه خروجی پروژه'), ('projects.delete', 'حذف پروژه')]),
    ('متعاملین', [('parties.view', 'مشاهده فهرست متعاملین'), ('parties.create', 'ثبت متعامل'), ('parties.edit', 'ویرایش متعامل'), ('parties.delete', 'حذف متعامل')]),
    ('قرارداد اصلی', [('contracts.view', 'مشاهده قرارداد اصلی'), ('contracts.create', 'ثبت قرارداد اصلی'), ('contracts.edit', 'ویرایش قرارداد اصلی')]),
    ('قراردادهای فرعی', [('secondary_contracts.view', 'مشاهده قراردادهای فرعی'), ('secondary_contracts.create', 'ثبت قرارداد فرعی'), ('secondary_contracts.edit', 'ویرایش قرارداد فرعی'), ('secondary_contracts.delete', 'حذف قرارداد فرعی'), ('secondary_contracts.code.view', 'مشاهده کد تأیید قرارداد فرعی')]),
    ('برآورد پروژه', [('estimates.view', 'مشاهده متره و برآورد'), ('estimates.create', 'ساخت نسخه یا ردیف برآورد'), ('estimates.edit', 'ویرایش و فعال‌سازی برآورد'), ('estimates.import', 'ورود برآورد از اکسل'), ('estimates.export', 'خروجی اکسل برآورد'), ('estimates.template', 'دانلود نمونهٔ ورود برآورد')]),
    ('برنامه و منابع', [('plans.view', 'مشاهده برنامه و منابع'), ('plans.edit', 'ویرایش برنامه و منابع')]),
    ('هزینه و گزارش پروژه', [('project_management_reports.view', 'مشاهده گزارش یکپارچه پروژه'), ('project_management_reports.export', 'خروجی اکسل و PDF گزارش پروژه')]),
]

ALL_PERMISSION_CODES = {
    code for _, permissions in PERMISSION_GROUPS for code, _ in permissions
}

LEGACY_PERMISSION_MAP = {
    'dashboard': ['dashboard.view'],
    'admin_dashboard': ['admin_dashboard.view'],
    'petty_cash': ['petty_cash.view', 'petty_cash.create', 'petty_cash.autocomplete'],
    'petty_cash_reports': ['petty_cash_reports.view', 'petty_cash_records.edit', 'petty_cash_records.delete', 'petty_cash_reports.export', 'petty_cash.receipt.view'],
    'daily_worker': ['daily_workers.view', 'daily_workers.create', 'daily_workers.autocomplete'],
    'daily_worker_reports': ['daily_worker_reports.view', 'daily_worker_records.edit', 'daily_worker_records.delete', 'daily_worker_reports.export'],
    'project_wbs': ['project_wbs.view', 'project_wbs.create', 'project_wbs.edit', 'project_wbs.delete', 'project_wbs.import', 'project_wbs.export', 'project_wbs.template'],
    'project_progress': ['project_progress.view', 'project_progress.update', 'project_progress.export'],
    'estimates': ['estimates.view', 'estimates.create', 'estimates.edit', 'estimates.import', 'estimates.export', 'estimates.template'],
    'project_management_reports': ['project_management_reports.view', 'project_management_reports.export'],
    'users': ['users.view', 'users.create', 'users.edit', 'users.delete', 'users.assign_roles', 'users.logs.view', 'roles.manage'],
}

ENDPOINT_PERMISSIONS = {
    'admin_dashboard': ('admin_dashboard.view',), 'dashboard': ('dashboard.view',),
    'petty_cash': ('petty_cash.view',), 'add_petty_cash': ('petty_cash.create',), 'autocomplete_petty_cash_field': ('petty_cash.autocomplete',), 'petty_cash_reports': ('petty_cash_reports.view',), 'export_petty_cash_reports': ('petty_cash_reports.export',), 'edit_petty_cash': ('petty_cash_records.edit',), 'delete_petty_cash': ('petty_cash_records.delete',),
    'daily_worker': ('daily_workers.view',), 'add_daily_worker': ('daily_workers.create',), 'autocomplete_daily_worker_field': ('daily_workers.autocomplete',), 'daily_worker_reports': ('daily_worker_reports.view',), 'export_daily_worker_reports': ('daily_worker_reports.export',), 'edit_daily_worker': ('daily_worker_records.edit',), 'delete_daily_worker': ('daily_worker_records.delete',), 'delete_multiple_daily_worker': ('daily_worker_records.delete',),
    'project_wbs': ('project_wbs.view',), 'add_project_wbs': ('project_wbs.create',), 'edit_project_wbs': ('project_wbs.edit',), 'save_selected_project_wbs': ('project_wbs.edit',), 'delete_project_wbs': ('project_wbs.delete',), 'delete_selected_project_wbs': ('project_wbs.delete',), 'import_project_wbs': ('project_wbs.import',), 'download_project_wbs_current': ('project_wbs.export',), 'download_project_wbs_template': ('project_wbs.template',), 'project_progress': ('project_progress.view',), 'project_progress_data': ('project_progress.view',), 'project_wbs_options': ('project_progress.view',), 'download_project_progress_excel': ('project_progress.export',), 'update_wbs_manual_progress': ('project_progress.update',),
    'petty_cash_by_date_range': ('petty_cash_reports.view',), 'petty_cash_by_date': ('petty_cash_reports.view',), 'petty_cash_chart_data': ('petty_cash_reports.view',), 'daily_workers_by_date_range': ('daily_worker_reports.view',),
    'project_upload': ('petty_cash.receipt.view',), 'legacy_project_upload': ('petty_cash.receipt.view',),
    # Project selection is authorized by the user's assigned project IDs in
    # select_project itself; requiring a separate role permission here blocks
    # users who were explicitly assigned multiple projects.
    'project_contracts': ('contracts.view', 'contracts.create', 'contracts.edit'),
    'calculate_project_contract_period': ('contracts.view', 'secondary_contracts.view'),
    'secondary_contracts': ('secondary_contracts.view', 'secondary_contracts.create', 'secondary_contracts.edit', 'secondary_contracts.delete'),
    'estimates': ('estimates.view',), 'create_estimate_version': ('estimates.create',),
    'import_estimates': ('estimates.import',), 'export_estimates': ('estimates.export',),
    'download_estimate_template': ('estimates.template',),
    'activate_estimate_version': ('estimates.edit',), 'save_estimate_item': ('estimates.create', 'estimates.edit'),
    'delete_estimate_version': ('estimates.edit',), 'delete_estimate_item': ('estimates.edit',), 'activity_plans': ('plans.view', 'plans.edit'),
    'project_management_reports': ('project_management_reports.view',),
    'create_project_route': ('projects.create',), 'edit_project_route': ('projects.edit',), 'begin_project_export': ('projects.export',), 'download_project_export': ('projects.export',), 'cancel_project_export_route': ('projects.delete',), 'delete_project_route': ('projects.delete',),
    'users': ('users.view',), 'get_permissions_route': ('users.assign_roles',), 'get_user_logs': ('users.logs.view',), 'add_user': ('users.create',), 'delete_user': ('users.delete',), 'edit_user': ('users.edit',), 'update_permissions': ('users.assign_roles',),
    'roles': ('roles.manage',), 'create_role': ('roles.manage',), 'edit_role': ('roles.manage',), 'delete_role': ('roles.manage',),
}


def _effective_permission_codes():
    user = session.get('user', {})
    username = user.get('username')
    if not username:
        return set()
    if username == 'admin':
        return set(ALL_PERMISSION_CODES)
    cache = getattr(g, '_effective_permission_cache', None)
    if cache is not None:
        return cache

    conn = utils.get_auth_db_connection()
    try:
        role_rows = conn.execute('''
            SELECT rp.permission_code
            FROM user_roles ur
            JOIN role_permissions rp ON rp.role_id = ur.role_id
            WHERE ur.username = ?
        ''', (username,)).fetchall()
        effective = {row['permission_code'] for row in role_rows}
        override_rows = conn.execute(
            'SELECT permission_code, effect FROM user_permission_overrides WHERE username = ?',
            (username,)
        ).fetchall()
        for row in override_rows:
            if row['effect'] == 'allow':
                effective.add(row['permission_code'])
            else:
                effective.discard(row['permission_code'])
    finally:
        conn.close()
    g._effective_permission_cache = effective
    return effective


def has_permission(permission_code):
    """Check granular permissions while accepting legacy page keys during transition."""
    user = session.get('user', {})
    if user.get('username') == 'admin':
        return True
    effective = _effective_permission_codes()
    legacy_codes = LEGACY_PERMISSION_MAP.get(permission_code)
    if legacy_codes is not None:
        return any(code in effective for code in legacy_codes)
    return permission_code in effective


def has_any_permission():
    return bool(_effective_permission_codes())


def initialize_permission_system():
    """Create the role/permission catalog and migrate existing page grants once."""
    conn = utils.get_auth_db_connection()
    try:
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS permissions (
                code TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                category TEXT NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS roles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                description TEXT NOT NULL DEFAULT '',
                legacy_key TEXT UNIQUE,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS role_permissions (
                role_id INTEGER NOT NULL,
                permission_code TEXT NOT NULL,
                PRIMARY KEY (role_id, permission_code),
                FOREIGN KEY (role_id) REFERENCES roles(id) ON DELETE CASCADE,
                FOREIGN KEY (permission_code) REFERENCES permissions(code) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS user_roles (
                username TEXT NOT NULL,
                role_id INTEGER NOT NULL,
                PRIMARY KEY (username, role_id),
                FOREIGN KEY (username) REFERENCES users(username) ON DELETE CASCADE,
                FOREIGN KEY (role_id) REFERENCES roles(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS user_permission_overrides (
                username TEXT NOT NULL,
                permission_code TEXT NOT NULL,
                effect TEXT NOT NULL CHECK (effect IN ('allow', 'deny')),
                PRIMARY KEY (username, permission_code),
                FOREIGN KEY (username) REFERENCES users(username) ON DELETE CASCADE,
                FOREIGN KEY (permission_code) REFERENCES permissions(code) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS app_migrations (
                migration_key TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS active_sessions (
                session_id TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                created_at TEXT NOT NULL,
                last_activity_at TEXT NOT NULL,
                FOREIGN KEY (username) REFERENCES users(username) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS secondary_contract_viewers (
                username TEXT PRIMARY KEY,
                party_id INTEGER NOT NULL,
                project_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (party_id, project_id),
                FOREIGN KEY (username) REFERENCES users(username) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_active_sessions_user_activity
                ON active_sessions (username, last_activity_at);
        ''')
        for order, (category, permissions) in enumerate(PERMISSION_GROUPS):
            for code, label in permissions:
                conn.execute(
                    '''INSERT INTO permissions (code, label, category, sort_order) VALUES (?, ?, ?, ?)
                       ON CONFLICT(code) DO UPDATE SET label = excluded.label,
                       category = excluded.category, sort_order = excluded.sort_order''',
                    (code, label, category, order)
                )



        migration_key = 'granular_roles_v1'
        already_migrated = conn.execute(
            'SELECT 1 FROM app_migrations WHERE migration_key = ?', (migration_key,)
        ).fetchone()
        if not already_migrated:
            users = conn.execute('SELECT username, role, permissions FROM users').fetchall()
            for user in users:
                try:
                    legacy = json.loads(user['permissions'] or '{}')
                except (TypeError, json.JSONDecodeError):
                    legacy = {}
                granted = set()
                if user['username'] == 'admin':
                    granted.update(ALL_PERMISSION_CODES)
                elif user['role'] != 'admin':
                    for legacy_key, codes in LEGACY_PERMISSION_MAP.items():
                        if legacy.get(legacy_key):
                            granted.update(codes)
                if not granted:
                    continue
                signature = '\n'.join(sorted(granted))
                legacy_key = hashlib.sha256(signature.encode('utf-8')).hexdigest()
                role_name = f"دسترسی‌های قبلی {legacy_key[:8]}"
                conn.execute(
                    'INSERT OR IGNORE INTO roles (name, description, legacy_key, created_at) VALUES (?, ?, ?, ?)',
                    (role_name, 'نقش مهاجرت‌شده از دسترسی‌های قبلی', legacy_key, datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
                )
                role_id = conn.execute('SELECT id FROM roles WHERE legacy_key = ?', (legacy_key,)).fetchone()['id']
                conn.executemany(
                    'INSERT OR IGNORE INTO role_permissions (role_id, permission_code) VALUES (?, ?)',
                    [(role_id, code) for code in granted]
                )
                conn.execute(
                    'INSERT OR IGNORE INTO user_roles (username, role_id) VALUES (?, ?)',
                    (user['username'], role_id)
                )
            conn.execute(
                'INSERT INTO app_migrations (migration_key, applied_at) VALUES (?, ?)',
                (migration_key, datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
            )

        # Retire the old account-level admin flag for every account except the
        # reserved username "admin". Legacy roles created from the old
        # account-level permission fields are removed from former admin-type
        # accounts; explicitly-created roles (legacy_key IS NULL) remain.
        single_admin_migration = 'single_admin_account_v1'
        if not conn.execute(
                'SELECT 1 FROM app_migrations WHERE migration_key = ?',
                (single_admin_migration,)
        ).fetchone():
            conn.execute('''
                DELETE FROM user_roles
                WHERE username = 'admin' AND role_id IN (
                    SELECT id FROM roles WHERE legacy_key IS NOT NULL
                )
            ''')
            former_admins = conn.execute(
                "SELECT username FROM users WHERE username != 'admin' AND role = 'admin'"
            ).fetchall()
            for former_admin in former_admins:
                username = former_admin['username']
                conn.execute(
                    "UPDATE users SET role = 'user', permissions = '{}' WHERE username = ?",
                    (username,)
                )
                conn.execute('''
                    DELETE FROM user_roles
                    WHERE username = ? AND role_id IN (
                        SELECT id FROM roles WHERE legacy_key IS NOT NULL
                    )
                ''', (username,))
                has_any_role = conn.execute(
                    'SELECT 1 FROM user_roles WHERE username = ? LIMIT 1',
                    (username,)
                ).fetchone()
            conn.execute(
                'INSERT INTO app_migrations (migration_key, applied_at) VALUES (?, ?)',
                (single_admin_migration, datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
            )

        # Remove obsolete per-dashboard-card permissions introduced by an
        # earlier dashboard layout. The dashboard now follows each module's
        # existing view permission, which remains manageable in role settings.
        dashboard_card_cleanup = 'dashboard_card_permissions_cleanup_v1'
        if not conn.execute(
                'SELECT 1 FROM app_migrations WHERE migration_key = ?',
                (dashboard_card_cleanup,)
        ).fetchone():
            conn.execute(
                "DELETE FROM role_permissions WHERE permission_code LIKE 'dashboard.card.%'"
            )
            conn.execute(
                "DELETE FROM user_permission_overrides WHERE permission_code LIKE 'dashboard.card.%'"
            )
            conn.execute(
                "DELETE FROM permissions WHERE code LIKE 'dashboard.card.%'"
            )
            conn.execute(
                'INSERT INTO app_migrations (migration_key, applied_at) VALUES (?, ?)',
                (dashboard_card_cleanup, datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
            )
        conn.commit()
    finally:
        conn.close()


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user' not in session:
            flash('لطفاً ابتدا وارد سیستم شوید.', 'error')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function


def role_required(role):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            user = session.get('user', {})
            allowed = (user.get('username') == 'admin') if role == 'admin' else has_permission(role)
            if not user or not allowed:
                flash('شما به این بخش دسترسی ندارید.', 'error')
                return redirect(url_for('admin_dashboard'))
            return f(*args, **kwargs)
        return decorated_function
    return decorator


def _can_manage_user(username):
    if session.get('user', {}).get('username') == 'admin':
        return True
    conn = utils.get_auth_db_connection()
    try:
        row = conn.execute('''
            SELECT u.role, up.project_id
            FROM users u
            LEFT JOIN user_projects up ON up.username = u.username
            WHERE u.username = ?
        ''', (username,)).fetchone()
        if not row:
            return False
        if username == 'admin':
            return False
        assigned_projects = utils.get_user_project_ids(username)
        return session.get('active_project_id') in assigned_projects
    finally:
        conn.close()


def _can_manage_projects(permission_code='projects.edit', project_id=None):
    user = session.get('user', {})
    if user.get('username') == 'admin':
        return True
    if not has_permission(permission_code):
        return False
    if project_id is None:
        return True
    return project_id in utils.get_user_project_ids(user.get('username', ''))


def _selected_role_ids(form_values):
    try:
        requested = {int(value) for value in form_values if str(value).isdigit()}
    except (TypeError, ValueError):
        return set()
    if not requested:
        return set()
    conn = utils.get_auth_db_connection()
    try:
        found = {row['id'] for row in conn.execute(
            f"SELECT id FROM roles WHERE id IN ({','.join('?' for _ in requested)})",
            tuple(requested)
        ).fetchall()}
    finally:
        conn.close()
    return requested if requested == found else None


def _replace_user_roles(conn, username, role_ids):
    conn.execute('DELETE FROM user_roles WHERE username = ?', (username,))
    conn.executemany(
        'INSERT INTO user_roles (username, role_id) VALUES (?, ?)',
        [(username, role_id) for role_id in sorted(role_ids)]
    )


def _project_date_to_storage(value):
    """Convert a Shamsi project date from the form to the stored ISO date."""
    value = (value or '').strip()
    if not value:
        return None
    persian_digits = '۰۱۲۳۴۵۶۷۸۹'
    arabic_digits = '٠١٢٣٤٥٦٧٨٩'
    value = value.translate(str.maketrans(persian_digits + arabic_digits,
                                         '0123456789' * 2)).replace('-', '/').replace('.', '/')
    parts = value.split('/')
    if len(parts) != 3:
        raise ValueError('تاریخ شروع را به صورت شمسی وارد کنید.')
    try:
        jalali_date = jdatetime.date(*(int(part) for part in parts))
        return jalali_date.togregorian().isoformat()
    except (TypeError, ValueError):
        raise ValueError('تاریخ شمسی واردشده معتبر نیست.')


def _project_date_to_jalali(value):
    """Format stored Gregorian ISO project dates for Persian page display."""
    if not value:
        return ''
    try:
        gregorian_date = datetime.strptime(value[:10], '%Y-%m-%d').date()
        jalali_date = jdatetime.date.fromgregorian(date=gregorian_date)
        return jalali_date.strftime('%Y/%m/%d')
    except (TypeError, ValueError):
        return value


def _excel_jalali_date_text(value):
    """Convert ISO Gregorian date/date-time text to a Shamsi date for exports."""
    return utils.excel_date_text(value)


def _project_lock_response(project_id, endpoint):
    if not project_id or endpoint in {
        'users', 'download_project_export', 'delete_project_route',
        'cancel_project_export_route'
    }:
        return None
    lock = utils.get_project_deletion_lock(project_id)
    if not lock or not lock['deletion_token']:
        return None
    started_at = lock['deletion_started_at']
    try:
        started = datetime.strptime(started_at, '%Y-%m-%d %H:%M:%S')
        if datetime.utcnow() - started > timedelta(hours=12):
            old_token = lock['deletion_token']
            utils.unlock_project(project_id, old_token)
            shutil.rmtree(os.path.join(utils.PROJECT_EXPORT_FOLDER, old_token), ignore_errors=True)
            return None
    except (TypeError, ValueError):
        pass
    return render_template('project_locked.html', project_name=utils.get_project_name(project_id),
                           is_admin=session.get('user', {}).get('username') == 'admin')


def _project_export_paths(token):
    if not re.fullmatch(r'[0-9a-f]{32}', token or ''):
        abort(404)
    export_dir = os.path.join(utils.PROJECT_EXPORT_FOLDER, token)
    return export_dir, os.path.join(export_dir, 'project_data.xlsx'), os.path.join(export_dir, 'project_archive.zip')


def _project_attachment_link_map(project_id):
    """Map stored upload references to their relative locations in the ZIP."""
    sources = [(utils.get_project_upload_folder(project_id), 'project_uploads',
                f'/project_uploads/{int(project_id)}')]
    if int(project_id) == 1:
        sources.append((utils.UPLOAD_FOLDER, 'legacy_uploads', '/static/uploads'))

    aliases = {}

    def register(alias, entry):
        alias = unquote(str(alias or '')).replace('\\', '/').strip()
        if not alias:
            return
        if alias in aliases and aliases[alias] != entry:
            aliases[alias] = None
        else:
            aliases[alias] = entry

    for folder, archive_label, stored_prefix in sources:
        if not os.path.isdir(folder):
            continue
        for root, _, filenames in os.walk(folder):
            for filename in filenames:
                full_path = os.path.join(root, filename)
                relative_path = os.path.relpath(full_path, folder).replace(os.sep, '/')
                # The workbook lives one directory below the ZIP project root.
                archive_target = f'../attachments/{archive_label}/{relative_path}'
                entry = (filename, archive_target)
                for alias in (
                    f'{stored_prefix}/{relative_path}',
                    f'/{archive_label}/{relative_path}',
                    f'{archive_label}/{relative_path}',
                    relative_path,
                    filename,
                    full_path,
                ):
                    register(alias, entry)
    return aliases


def _project_attachment_for_cell(value, link_map):
    if not isinstance(value, str) or not value.strip():
        return None
    raw = unquote(value.strip()).replace('\\', '/')
    parsed_path = unquote(urlsplit(raw).path).replace('\\', '/')
    for candidate in (parsed_path, parsed_path.lstrip('/'), raw, raw.lstrip('/'), os.path.basename(parsed_path)):
        entry = link_map.get(candidate)
        if entry:
            return entry
    return None


def _write_project_workbook(project, db_path, output_path, attachment_link_map):
    import xlsxwriter

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    workbook = xlsxwriter.Workbook(output_path, {'constant_memory': True})
    workbook_closed = False
    used_sheet_names = set()

    def add_sheet(base_name):
        cleaned = re.sub(r'[\\/*?:\[\]]', '_', base_name).strip() or 'Data'
        cleaned = cleaned[:31]
        name = cleaned
        suffix = 2
        while name in used_sheet_names:
            ending = f'_{suffix}'
            name = cleaned[:31 - len(ending)] + ending
            suffix += 1
        used_sheet_names.add(name)
        sheet = workbook.add_worksheet(name)
        sheet.right_to_left()
        return sheet

    try:
        conn.execute('PRAGMA busy_timeout = 30000')
        conn.execute('BEGIN IMMEDIATE')
        metadata_sheet = add_sheet('مشخصات پروژه')
        label_format = utils.excel_add_format(workbook, {'border': 1, 'bg_color': '#DCE6F1'})
        default_format = utils.excel_add_format(workbook, {'border': 1})
        number_format = default_format
        money_format = utils.excel_add_format(workbook, {'border': 1, 'num_format': '#,##0'})
        hyperlink_format = utils.excel_add_format(workbook, {'font_color': '#0563C1', 'underline': 1})
        metadata = (
            ('نام پروژه', project['name']),
            ('نام کارفرما', project['employer_name']),
            ('تاریخ شروع بکار', project['start_date']),
            ('مدت قرارداد (ماه)', project['contract_duration_months']),
            ('مبلغ برآورد', project['estimate_amount']),
            ('شناسه پروژه', project['id']),
        )
        for row_index, (label, value) in enumerate(metadata):
            metadata_sheet.write_string(row_index, 0, label, label_format)
            if value is None:
                metadata_sheet.write_blank(row_index, 1, None, default_format)
            elif isinstance(value, (int, float)):
                value_format = money_format if utils.is_excel_money_field(label) else number_format
                metadata_sheet.write_number(row_index, 1, value, value_format)
            elif utils.is_excel_money_field(label) and utils.excel_numeric_value(str(value)) is not None:
                metadata_sheet.write_number(
                    row_index, 1, utils.excel_numeric_value(str(value)), money_format
                )
            else:
                metadata_sheet.write_string(row_index, 1, str(_excel_jalali_date_text(str(value))), default_format)
        metadata_sheet.set_column(0, 0, 26)
        metadata_sheet.set_column(1, 1, 40)
        utils.style_xlsxwriter_worksheet(workbook, metadata_sheet, len(metadata) - 1, 1, autofit=False)

        table_names = [row['name'] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall() if row['name'] not in {
            'users', 'projects', 'user_projects', 'permissions', 'roles',
            'role_permissions', 'user_roles', 'user_permission_overrides', 'app_migrations'
        }]
        for table_name in table_names:
            quoted_table = '"' + table_name.replace('"', '""') + '"'
            columns = [row['name'] for row in conn.execute(f'PRAGMA table_info({quoted_table})').fetchall()]
            if not columns:
                continue
            cursor = conn.execute(f'SELECT * FROM {quoted_table}')
            first_record = cursor.fetchone()
            if first_record is None:
                continue
            sheet = add_sheet(table_name)
            header_format = utils.excel_add_format(workbook, {'bg_color': '#DCE6F1', 'border': 1, 'text_wrap': True})
            money_columns = {
                index for index, column in enumerate(columns)
                if utils.is_excel_money_field(column, table_name)
            }
            for col_index, column in enumerate(columns):
                header_text = utils.excel_header_text(column)
                sheet.write_string(0, col_index, header_text, header_format)
                column_width = min(34, max(14, len(header_text) * 1.25 + 2))
                sheet.set_column(col_index, col_index, column_width)
            row_index = 1
            for record in chain((first_record,), cursor):
                for col_index, value in enumerate(record):
                    value = _excel_jalali_date_text(value)
                    if value is None:
                        sheet.write_blank(row_index, col_index, None, default_format)
                    elif isinstance(value, str):
                        attachment = _project_attachment_for_cell(value, attachment_link_map)
                        if attachment:
                            filename, relative_target = attachment
                            target = quote(relative_target, safe='/')
                            sheet.write_url(
                                row_index, col_index, f'external:{target}',
                                hyperlink_format, filename
                            )
                        else:
                            numeric_value = utils.excel_numeric_value(value) if col_index in money_columns else None
                            if numeric_value is None:
                                sheet.write_string(row_index, col_index, value, default_format)
                            else:
                                sheet.write_number(row_index, col_index, numeric_value, money_format)
                    elif isinstance(value, (int, float)):
                        value_format = money_format if col_index in money_columns else number_format
                        sheet.write_number(row_index, col_index, value, value_format)
                    elif isinstance(value, bytes):
                        sheet.write_string(row_index, col_index, f'[دادهٔ باینری: {len(value)} بایت]', default_format)
                    else:
                        sheet.write_string(row_index, col_index, str(value), default_format)
                row_index += 1
            sheet.freeze_panes(1, 0)
            sheet.autofilter(0, 0, max(0, row_index - 1), len(columns) - 1)
            sheet.set_row(0, 24)
            utils.style_xlsxwriter_worksheet(
                workbook, sheet, row_index - 1, len(columns) - 1, autofit=False
            )
        workbook.close()
        workbook_closed = True
        conn.commit()
    except Exception:
        if not workbook_closed:
            try:
                workbook.close()
            except Exception:
                pass
        conn.rollback()
        raise
    finally:
        conn.close()


def _create_project_export(project, token=None):
    project_id = int(project['id'])
    db_path = utils.get_project_db_path(project_id)
    if not os.path.isfile(db_path):
        raise ValueError('فایل دیتابیس پروژه پیدا نشد؛ هیچ اطلاعاتی حذف نشد.')

    token = token or uuid.uuid4().hex
    export_dir, xlsx_path, zip_path = _project_export_paths(token)
    os.makedirs(export_dir, exist_ok=False)
    safe_name = re.sub(r'[^\w.-]+', '_', project['name'], flags=re.UNICODE).strip('_') or f'project_{project_id}'
    try:
        attachment_link_map = _project_attachment_link_map(project_id)
        _write_project_workbook(project, db_path, xlsx_path, attachment_link_map)
        with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(xlsx_path, arcname=f'{safe_name}/project_data.xlsx')
            archive.writestr(f'{safe_name}/README.txt',
                             'این بسته شامل خروجی اکسل همهٔ جدول‌های پروژه و فایل‌های پیوست‌شده است.\n')
            upload_dirs = [(utils.get_project_upload_folder(project_id), 'project_uploads')]
            if project_id == 1:
                upload_dirs.append((utils.UPLOAD_FOLDER, 'legacy_uploads'))
            for folder, label in upload_dirs:
                if not os.path.isdir(folder):
                    continue
                for root, _, filenames in os.walk(folder):
                    for filename in filenames:
                        full_path = os.path.join(root, filename)
                        relative_path = os.path.relpath(full_path, folder).replace(os.sep, '/')
                        archive.write(full_path, arcname='/'.join(
                            (safe_name, 'attachments', label, relative_path)
                        ))
        return token
    except Exception:
        shutil.rmtree(export_dir, ignore_errors=True)
        raise


def _delete_project_data(project_id, token):
    project_id = int(project_id)
    export_dir, _, _ = _project_export_paths(token)
    quarantine = os.path.join(export_dir, 'pending_delete')
    os.makedirs(quarantine, exist_ok=True)
    moved_paths = []

    paths_to_move = [
        (utils.get_project_upload_folder(project_id), os.path.join(quarantine, 'project_uploads')),
    ]
    if project_id == 1:
        paths_to_move.append((utils.UPLOAD_FOLDER, os.path.join(quarantine, 'legacy_uploads')))
    else:
        db_path = utils.get_project_db_path(project_id)
        checkpoint = sqlite3.connect(db_path, timeout=30)
        try:
            checkpoint.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        finally:
            checkpoint.close()
        for suffix, label in (('', 'project.db'), ('-wal', 'project.db-wal'),
                              ('-shm', 'project.db-shm'), ('-journal', 'project.db-journal')):
            paths_to_move.append((db_path + suffix, os.path.join(quarantine, label)))

    try:
        for source, destination in paths_to_move:
            if os.path.exists(source):
                os.replace(source, destination)
                moved_paths.append((source, destination))

        conn = utils.get_auth_db_connection()
        try:
            if project_id == 1:
                conn.execute('BEGIN IMMEDIATE')
                protected_tables = {
                    'users', 'projects', 'user_projects', 'permissions', 'roles',
                    'role_permissions', 'user_roles', 'user_permission_overrides', 'app_migrations'
                }
                table_names = [row['name'] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()]
                for table_name in table_names:
                    if table_name not in protected_tables:
                        quoted = '"' + table_name.replace('"', '""') + '"'
                        conn.execute(f'DROP TABLE IF EXISTS {quoted}')
                conn.execute('DELETE FROM user_projects WHERE project_id = ?', (project_id,))
                conn.execute('DELETE FROM projects WHERE id = ?', (project_id,))
            else:
                conn.execute('BEGIN IMMEDIATE')
                conn.execute('DELETE FROM user_projects WHERE project_id = ?', (project_id,))
                conn.execute('DELETE FROM projects WHERE id = ?', (project_id,))
            conn.commit()
        finally:
            conn.close()
    except Exception:
        for source, destination in reversed(moved_paths):
            if os.path.exists(destination):
                os.makedirs(os.path.dirname(source), exist_ok=True)
                os.replace(destination, source)
        shutil.rmtree(quarantine, ignore_errors=True)
        raise

    shutil.rmtree(export_dir)


def _initial_setup_stage():
    """Return the persisted first-run step until the required logout occurs."""
    conn = utils.get_auth_db_connection()
    try:
        admin = conn.execute(
            "SELECT must_change_password FROM users WHERE username='admin'"
        ).fetchone()
        if admin and admin['must_change_password']:
            return 'password'

        setting = conn.execute(
            "SELECT setting_value FROM app_settings WHERE setting_key='initial_setup_completed'"
        ).fetchone()
        if not setting or setting['setting_value'] != '0':
            return None

        if not admin:
            return 'password'

        employer = conn.execute(
            "SELECT 1 FROM parties WHERE party_type='employer' AND is_active=1 LIMIT 1"
        ).fetchone()
        if not employer:
            return 'employer'

        project = conn.execute(
            'SELECT 1 FROM projects WHERE deletion_token IS NULL LIMIT 1'
        ).fetchone()
        if not project:
            return 'project'

        return 'logout'
    finally:
        conn.close()


def init_auth_system(app):
    initialize_permission_system()
    app.permanent_session_lifetime = SESSION_IDLE_TIMEOUT
    app.jinja_env.globals['can_permission'] = has_permission
    app.jinja_env.globals['can_any_permission'] = has_any_permission

    @app.context_processor
    def inject_project_switch_visibility():
        user = session.get('user')
        projects = utils.list_projects() if user else []
        if not user or len(projects) <= 1:
            return {'show_project_switch': False, 'hide_parties_project_return': False}
        if user.get('username') == 'admin':
            available_count = len(projects)
        else:
            assigned_ids = set(utils.get_user_project_ids(user['username']))
            available_count = sum(project['id'] in assigned_ids for project in projects)
        hide_parties_return = bool(
            request.endpoint == 'parties_directory'
            and session.get('active_project_id')
            and available_count > 1
        )
        return {
            'show_project_switch': available_count > 1 and not hide_parties_return,
            'hide_parties_project_return': hide_parties_return,
        }

    @app.context_processor
    def inject_initial_setup_stage():
        user = session.get('user') or {}
        stage = _initial_setup_stage() if user.get('username') == 'admin' else None
        return {
            'initial_setup_stage': stage,
            'admin_password_change_required': stage == 'password',
        }

    @app.before_request
    def enforce_login_session_activity():
        endpoint = request.endpoint
        if endpoint in {'login', 'static', 'service_worker_file'}:
            return None
        user = session.get('user')
        if not user:
            return None
        session_id = session.get(LOGIN_SESSION_KEY)
        if _touch_login_session(user.get('username'), session_id):
            return None
        session.clear()
        flash('به‌دلیل ۱۰ دقیقه بی‌فعالیتی از سیستم خارج شدید. لطفاً دوباره وارد شوید.', 'error')
        return redirect(url_for('login'))

    @app.before_request
    def enforce_initial_setup():
        user = session.get('user') or {}
        if not user or request.endpoint in {'login', 'logout', 'static', 'service_worker_file'}:
            return None
        stage = _initial_setup_stage()
        if stage is None:
            return None
        if user.get('username') != 'admin':
            _clear_login_session()
            flash('مدیر سیستم هنوز راه‌اندازی اولیه را کامل نکرده است.', 'warning')
            return redirect(url_for('login'))

        endpoint = request.endpoint
        allowed = False
        if stage == 'password':
            allowed = endpoint == 'users' or (
                endpoint == 'edit_user' and request.method == 'POST'
                and request.form.get('username') == 'admin'
            )
            next_endpoint = 'users'
        elif stage == 'employer':
            allowed = endpoint == 'parties_directory'
            if endpoint == 'parties_directory' and request.method == 'POST':
                allowed = (
                    not request.form.get('party_id')
                    and request.form.get('action', 'save') == 'save'
                    and request.form.get('party_type') == 'employer'
                )
            next_endpoint = 'parties_directory'
        elif stage == 'project':
            allowed = endpoint == 'calculate_project_contract_period' or (
                endpoint == 'project_contracts' and (
                    request.method == 'GET'
                    or request.form.get('action') == 'create_project'
                )
            )
            next_endpoint = 'project_contracts'
        else:
            allowed = endpoint == 'project_contracts' and request.method == 'GET'
            next_endpoint = 'project_contracts'

        if allowed:
            return None
        flash('برای ادامه، مراحل راه‌اندازی اولیه را به‌ترتیب کامل کنید.', 'warning')
        return redirect(url_for(next_endpoint))

    @app.before_request
    def enforce_active_project():
        endpoint = request.endpoint
        if endpoint in {'login', 'logout', 'static', 'service_worker_file'}:
            return None

        user = session.get('user')
        if endpoint == 'print_secondary_contract':
            return None
        if not user:
            flash('لطفاً ابتدا وارد سیستم شوید.', 'error')
            return redirect(url_for('login'))
        viewer_conn = utils.get_auth_db_connection()
        try:
            viewer_scope = viewer_conn.execute(
                'SELECT project_id FROM secondary_contract_viewers WHERE username = ?',
                (user.get('username'),)
            ).fetchone()
        finally:
            viewer_conn.close()
        if viewer_scope and endpoint not in {
            'secondary_contracts', 'print_secondary_contract', 'logout',
            'static', 'service_worker_file', 'login'
        }:
            return 'Access Denied', 403
        project_management_endpoints = {
            'select_project', 'create_project_route', 'edit_project_route',
            'begin_project_export', 'download_project_export', 'delete_project_route',
            'cancel_project_export_route', 'parties_directory', 'project_contracts',
            'calculate_project_contract_period'
        }
        if endpoint in project_management_endpoints:
            return None
        if (
            endpoint == 'edit_user'
            and user.get('username') == 'admin'
            and request.method == 'POST'
            and request.form.get('username') == 'admin'
            and _initial_setup_stage() == 'password'
        ):
            return None

        if user.get('username') == 'admin':
            project_id = session.get('active_project_id')
            project_name = utils.get_project_name(project_id)
            if not project_name:
                projects = utils.list_projects()
                if len(projects) == 1:
                    project_id = projects[0]['id']
                    project_name = projects[0]['name']
                elif endpoint == 'users':
                    session.pop('active_project_id', None)
                    session.pop('active_project_name', None)
                    return None
                else:
                    session.pop('active_project_id', None)
                    session.pop('active_project_name', None)
                    return redirect(url_for('select_project'))
            session['active_project_id'] = project_id
            session['active_project_name'] = project_name
            locked_response = _project_lock_response(project_id, endpoint)
            if locked_response:
                return locked_response
            return None

        assigned_project_ids = utils.get_user_project_ids(user['username'])
        assigned_project_ids = [pid for pid in assigned_project_ids if utils.get_project_name(pid)]
        if not assigned_project_ids:
            _clear_login_session()
            flash('برای این کاربر پروژه‌ای تعیین نشده است؛ با مدیر سیستم تماس بگیرید.', 'error')
            return redirect(url_for('login'))

        active_project_id = session.get('active_project_id')
        if active_project_id not in assigned_project_ids:
            session.pop('active_project_id', None)
            session.pop('active_project_name', None)
            if len(assigned_project_ids) > 1:
                return redirect(url_for('select_project'))
            active_project_id = assigned_project_ids[0]
        session['active_project_id'] = active_project_id
        session['active_project_name'] = utils.get_project_name(active_project_id)
        locked_response = _project_lock_response(active_project_id, endpoint)
        if locked_response:
            return locked_response
        return None

    @app.before_request
    def enforce_endpoint_permission():
        endpoint = request.endpoint
        required = ENDPOINT_PERMISSIONS.get(endpoint)
        if required is None:
            return None
        if required == ('__any__',):
            allowed = has_any_permission()
        else:
            allowed = any(has_permission(permission) for permission in required)
        if allowed:
            return None
        if request.path.startswith('/api/') or request.is_json:
            return jsonify({'error': 'Access Denied'}), 403
        return 'Access Denied', 403

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        if request.method == 'POST':
            username = request.form['username'].lower()
            password = request.form['password']

            conn = utils.get_auth_db_connection()
            try:
                user = conn.execute(
                    'SELECT * FROM users WHERE username = ?', (username,)
                ).fetchone()
            finally:
                conn.close()

            if user and check_password_hash(user['password'], password):
                new_session_id = _create_login_session(
                    user['username'], session.get(LOGIN_SESSION_KEY)
                )
                if not new_session_id:
                    flash('این حساب هم‌اکنون دو نشست فعال دارد. ابتدا از یکی از نشست‌ها خارج شوید و دوباره تلاش کنید.', 'error')
                    return redirect(url_for('login'))
                session.clear()
                session.permanent = True
                session[LOGIN_SESSION_KEY] = new_session_id
                session['user'] = {
                    'username': user['username'],
                    'name': user['name'],
                    'role': user['role'],
                    'permissions': json.loads(user['permissions'])
                }
                flash('ورود با موفقیت انجام شد.', 'success')
                viewer_conn = utils.get_auth_db_connection()
                try:
                    viewer_scope = viewer_conn.execute(
                        'SELECT project_id FROM secondary_contract_viewers WHERE username = ?',
                        (user['username'],)
                    ).fetchone()
                finally:
                    viewer_conn.close()
                if viewer_scope:
                    session['active_project_id'] = viewer_scope['project_id']
                    session['active_project_name'] = utils.get_project_name(viewer_scope['project_id'])
                    return redirect(url_for('secondary_contracts'))
                if user['username'] == 'admin':
                    setup_stage = _initial_setup_stage()
                    if setup_stage == 'password':
                        return redirect(url_for('users'))
                    if setup_stage == 'employer':
                        return redirect(url_for('parties_directory'))
                    if setup_stage in {'project', 'logout'}:
                        return redirect(url_for('project_contracts'))
                    projects = utils.list_projects()
                    if len(projects) == 1:
                        if projects[0]['deletion_token']:
                            return redirect(url_for('select_project'))
                        session['active_project_id'] = projects[0]['id']
                        session['active_project_name'] = projects[0]['name']
                        utils.log_action(user['username'], 'ورود به پروژه', projects[0]['name'])
                        return redirect(url_for('root_route'))
                    return redirect(url_for('select_project'))

                project_ids = utils.get_user_project_ids(user['username'])
                available_projects = [project for project in utils.list_projects()
                                      if project['id'] in project_ids]
                if not available_projects:
                    _clear_login_session()
                    flash('برای این کاربر پروژه‌ای تعیین نشده است؛ با مدیر سیستم تماس بگیرید.', 'error')
                    return redirect(url_for('login'))
                if len(available_projects) > 1:
                    return redirect(url_for('select_project'))
                if available_projects[0]['deletion_token']:
                    return redirect(url_for('select_project'))
                session['active_project_id'] = available_projects[0]['id']
                session['active_project_name'] = available_projects[0]['name']
                utils.log_action(user['username'], 'ورود به پروژه', session['active_project_name'])
                return redirect(url_for('root_route'))

            flash('نام کاربری یا رمز عبور اشتباه است.', 'error')
            return redirect(url_for('login'))

        return render_template('login.html')

    @app.route('/logout')
    def logout():
        username = session.get('user', {}).get('username')
        active_project_id = session.get('active_project_id')
        lock = utils.get_project_deletion_lock(active_project_id) if active_project_id else None
        if username and not (lock and lock['deletion_token']):
            utils.log_action(username, 'خروج از سیستم', 'خروج موفق')
        if username == 'admin' and _initial_setup_stage() == 'logout':
            conn = utils.get_auth_db_connection()
            try:
                conn.execute(
                    "UPDATE app_settings SET setting_value='1' WHERE setting_key='initial_setup_completed'"
                )
                conn.commit()
            finally:
                conn.close()
        _clear_login_session()
        flash('شما با موفقیت از سیستم خارج شدید.', 'success')
        return redirect(url_for('login'))

    @app.route('/select_project', methods=['GET', 'POST'])
    @login_required
    def select_project():
        user = session['user']
        if user.get('username') == 'admin':
            projects = utils.list_projects()
            allowed_project_ids = {project['id'] for project in projects}
        else:
            allowed_project_ids = set(utils.get_user_project_ids(user['username']))
            projects = [project for project in utils.list_projects() if project['id'] in allowed_project_ids]
        if not projects:
            flash('پروژه‌ای برای انتخاب وجود ندارد. با این حال می‌توانید فهرست متعاملین مشترک را ببینید.', 'info')
        if request.method == 'POST':
            project_id = request.form.get('project_id', type=int)
            project_name = utils.get_project_name(project_id)
            if not project_name or project_id not in allowed_project_ids:
                flash('پروژهٔ انتخاب‌شده معتبر نیست.', 'error')
                return redirect(url_for('select_project'))
            project_record = next((item for item in projects if item['id'] == project_id), None)
            if project_record and project_record['deletion_token']:
                flash('این پروژه برای تهیه خروجی و حذف موقتاً قفل شده است.', 'error')
                return redirect(url_for('users') if user.get('username') == 'admin' else url_for('select_project'))
            session['active_project_id'] = project_id
            session['active_project_name'] = project_name
            utils.log_action(user['username'], 'ورود به پروژه', project_name)
            return redirect(url_for('root_route'))

        return render_template('select_project.html', projects=projects)

    @app.route('/create_project', methods=['POST'])
    @login_required
    def create_project_route():
        flash('ساخت پروژه از صفحهٔ قراردادهای اصلی انجام می‌شود.', 'info')
        return redirect(url_for('project_contracts'))

    @app.route('/edit_project', methods=['POST'])
    @login_required
    def edit_project_route():
        flash('ویرایش مشخصات پروژه از صفحهٔ قراردادهای اصلی انجام می‌شود.', 'info')
        return redirect(url_for('project_contracts'))

    @app.route('/projects/<int:project_id>/export-before-delete', methods=['POST'])
    @login_required
    def begin_project_export(project_id):
        if not _can_manage_projects('projects.export', project_id):
            return 'Access Denied', 403
        project = next((item for item in utils.list_projects() if item['id'] == project_id), None)
        if not project:
            flash('پروژه پیدا نشد.', 'error')
            return redirect(url_for('project_contracts'))
        try:
            token = uuid.uuid4().hex
            old_token = utils.lock_project_for_export(project_id, token)
            if old_token is False or old_token is None:
                flash('این پروژه از قبل در حال آماده‌سازی خروجی یا حذف است.', 'error')
                return redirect(url_for('project_contracts'))
            if old_token:
                shutil.rmtree(os.path.join(utils.PROJECT_EXPORT_FOLDER, old_token), ignore_errors=True)
            token = _create_project_export(project, token)
            session['pending_project_export'] = {
                'token': token, 'project_id': project_id,
                'project_name': project['name'], 'downloaded': []
            }
            return render_template('project_export_ready.html', project=project, token=token)
        except Exception:
            if 'token' in locals():
                utils.unlock_project(project_id, token)
                shutil.rmtree(os.path.join(utils.PROJECT_EXPORT_FOLDER, token), ignore_errors=True)
            flash('ساخت خروجی پروژه ناموفق بود؛ پروژه حذف نشد.', 'error')
            return redirect(url_for('project_contracts'))

    @app.route('/projects/<int:project_id>/cancel-export', methods=['POST'])
    @login_required
    def cancel_project_export_route(project_id):
        if not _can_manage_projects('projects.delete', project_id):
            return 'Access Denied', 403
        lock = utils.get_project_deletion_lock(project_id)
        if lock and lock['deletion_token']:
            token = lock['deletion_token']
            utils.unlock_project(project_id, token)
            shutil.rmtree(os.path.join(utils.PROJECT_EXPORT_FOLDER, token), ignore_errors=True)
            pending = session.get('pending_project_export') or {}
            if pending.get('token') == token:
                session.pop('pending_project_export', None)
            flash('فرایند خروجی و حذف پروژه لغو شد؛ اطلاعات پروژه باقی ماند.', 'success')
        return redirect(url_for('project_contracts'))

    @app.route('/project-export/<token>/<kind>')
    @login_required
    def download_project_export(token, kind):
        pending = session.get('pending_project_export') or {}
        if (not _can_manage_projects('projects.export', pending.get('project_id'))
                or kind not in {'excel', 'zip'}):
            return 'Access Denied', 403
        if pending.get('token') != token:
            abort(404)
        export_dir, xlsx_path, zip_path = _project_export_paths(token)
        file_path = xlsx_path if kind == 'excel' else zip_path
        if not os.path.isfile(file_path):
            abort(404)
        pending['downloaded'] = list(set(pending.get('downloaded', []) + [kind]))
        session['pending_project_export'] = pending
        safe_name = re.sub(r'[^\w.-]+', '_', pending['project_name'], flags=re.UNICODE).strip('_') or 'project'
        return send_file(file_path, as_attachment=True,
                         download_name=f'{safe_name}_data.xlsx' if kind == 'excel' else f'{safe_name}_archive.zip')

    @app.route('/projects/<int:project_id>/delete', methods=['POST'])
    @login_required
    def delete_project_route(project_id):
        if not _can_manage_projects('projects.delete', project_id):
            return 'Access Denied', 403
        pending = session.get('pending_project_export') or {}
        if pending.get('project_id') != project_id or set(pending.get('downloaded', [])) != {'excel', 'zip'}:
            flash('ابتدا هر دو فایل اکسل و ZIP خروجی را دریافت کنید.', 'error')
            return redirect(url_for('project_contracts'))
        project = next((item for item in utils.list_projects() if item['id'] == project_id), None)
        if not project:
            flash('پروژه قبلاً حذف شده است.', 'error')
            session.pop('pending_project_export', None)
            return redirect(url_for('project_contracts'))
        lock = utils.get_project_deletion_lock(project_id)
        if not lock or lock['deletion_token'] != pending.get('token'):
            flash('فرایند حذف اعتبار ندارد؛ دوباره خروجی بگیرید.', 'error')
            session.pop('pending_project_export', None)
            return redirect(url_for('project_contracts'))
        confirmation = request.form.get('project_name_confirmation', '').strip()
        if confirmation != project['name']:
            flash('نام پروژه برای تأیید حذف درست وارد نشده است.', 'error')
            return render_template('project_export_ready.html', project=project, token=pending['token'])

        try:
            _delete_project_data(project_id, pending['token'])
            session.pop('pending_project_export', None)
            if session.get('active_project_id') == project_id:
                remaining = utils.list_projects()
                session.pop('active_project_id', None)
                session.pop('active_project_name', None)
                if len(remaining) == 1:
                    session['active_project_id'] = remaining[0]['id']
                    session['active_project_name'] = remaining[0]['name']
            flash('پروژه پس از تهیه و دریافت خروجی، از سرور حذف شد.', 'success')
        except Exception:
            flash('حذف پروژه کامل نشد. فایل خروجی نگهداری شد؛ دوباره تلاش کنید یا با پشتیبانی تماس بگیرید.', 'error')
            return redirect(url_for('project_contracts'))
        return redirect(url_for('project_contracts'))

    @app.route('/users')
    @login_required
    def users():
        if not has_permission('users.view'):
            flash('شما به این بخش دسترسی ندارید.', 'error')
            return redirect(url_for('admin_dashboard'))

        conn = utils.get_auth_db_connection()
        try:
            if session['user']['username'] == 'admin':
                user_rows = conn.execute('SELECT * FROM users').fetchall()
            else:
                user_rows = conn.execute(
                    '''SELECT u.* FROM users u
                       JOIN user_projects up ON up.username = u.username
                       WHERE up.project_id = ? AND u.username != 'admin' ''',
                    (session.get('active_project_id', 1),)
                ).fetchall()
        finally:
            conn.close()

        current_username = session['user']['username']
        if session['user'].get('username') == 'admin':
            project_choices = utils.list_projects()
        else:
            active_id = session.get('active_project_id')
            project_choices = [project for project in utils.list_projects() if project['id'] == active_id]
        prepared_users = []
        for row in user_rows:
            user_data = dict(row)
            user_data['project_ids'] = utils.get_user_project_ids(user_data['username'])
            roles_conn = utils.get_auth_db_connection()
            try:
                assigned_roles = roles_conn.execute('''
                    SELECT r.id, r.name FROM roles r
                    JOIN user_roles ur ON ur.role_id = r.id
                    WHERE ur.username = ? ORDER BY r.name COLLATE NOCASE
                ''', (user_data['username'],)).fetchall()
            finally:
                roles_conn.close()
            user_data['role_ids'] = [role['id'] for role in assigned_roles]
            user_data['acl_role_names'] = [role['name'] for role in assigned_roles]
            prepared_users.append(user_data)

        roles_conn = utils.get_auth_db_connection()
        try:
            available_roles = roles_conn.execute(
                'SELECT id, name, description FROM roles ORDER BY name COLLATE NOCASE'
            ).fetchall()
        finally:
            roles_conn.close()

        active_lock = utils.get_project_deletion_lock(session.get('active_project_id'))
        if not (active_lock and active_lock['deletion_token']):
            utils.log_action(session['user']['username'], 'مشاهده صفحه مدیریت کاربران')
        return render_template(
            'users.html', users=prepared_users, project_choices=project_choices,
            available_roles=[dict(role) for role in available_roles],
            can_assign_roles=has_permission('users.assign_roles'),
            can_manage_roles=has_permission('roles.manage')
        )

    @app.route('/roles')
    @login_required
    def roles():
        conn = utils.get_auth_db_connection()
        try:
            role_rows = conn.execute('''
                SELECT r.id, r.name, r.description, r.legacy_key,
                       COUNT(DISTINCT ur.username) AS assigned_user_count,
                       GROUP_CONCAT(DISTINCT u.name) AS assigned_user_names
                FROM roles r
                LEFT JOIN user_roles ur ON ur.role_id = r.id
                LEFT JOIN users u ON u.username = ur.username
                GROUP BY r.id ORDER BY r.name COLLATE NOCASE
            ''').fetchall()
            role_permissions = {}
            for row in role_rows:
                codes = conn.execute(
                    'SELECT permission_code FROM role_permissions WHERE role_id = ?',
                    (row['id'],)
                ).fetchall()
                role_permissions[row['id']] = {item['permission_code'] for item in codes}
        finally:
            conn.close()
        return render_template(
            'roles.html', roles=[dict(row) for row in role_rows],
            role_permissions=role_permissions, permission_groups=PERMISSION_GROUPS,
            permission_codes=ALL_PERMISSION_CODES
        )

    @app.route('/roles/create', methods=['POST'])
    @login_required
    def create_role():
        name = request.form.get('name', '').strip()
        description = request.form.get('description', '').strip()
        selected = set(request.form.getlist('permissions')) & ALL_PERMISSION_CODES
        if not name:
            flash('نام نقش را وارد کنید.', 'error')
            return redirect(url_for('roles'))
        conn = utils.get_auth_db_connection()
        try:
            cursor = conn.execute(
                'INSERT INTO roles (name, description, created_at) VALUES (?, ?, ?)',
                (name, description, datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
            )
            conn.executemany(
                'INSERT INTO role_permissions (role_id, permission_code) VALUES (?, ?)',
                [(cursor.lastrowid, code) for code in selected]
            )
            conn.commit()
            flash('نقش جدید ساخته شد.', 'success')
            utils.log_action(session['user']['username'], 'ساخت نقش دسترسی', name)
        except sqlite3.IntegrityError:
            conn.rollback()
            flash('نقشی با این نام وجود دارد.', 'error')
        finally:
            conn.close()
        return redirect(url_for('roles'))

    @app.route('/roles/<int:role_id>/edit', methods=['POST'])
    @login_required
    def edit_role(role_id):
        name = request.form.get('name', '').strip()
        description = request.form.get('description', '').strip()
        selected = set(request.form.getlist('permissions')) & ALL_PERMISSION_CODES
        if not name:
            flash('نام نقش را وارد کنید.', 'error')
            return redirect(url_for('roles'))
        conn = utils.get_auth_db_connection()
        try:
            if not conn.execute('SELECT 1 FROM roles WHERE id = ?', (role_id,)).fetchone():
                flash('نقش پیدا نشد.', 'error')
                return redirect(url_for('roles'))
            conn.execute('UPDATE roles SET name = ?, description = ? WHERE id = ?',
                         (name, description, role_id))
            conn.execute('DELETE FROM role_permissions WHERE role_id = ?', (role_id,))
            conn.executemany(
                'INSERT INTO role_permissions (role_id, permission_code) VALUES (?, ?)',
                [(role_id, code) for code in selected]
            )
            conn.commit()
            flash('نقش و دسترسی‌های آن به‌روزرسانی شد.', 'success')
            utils.log_action(session['user']['username'], 'ویرایش نقش دسترسی', name)
        except sqlite3.IntegrityError:
            conn.rollback()
            flash('نقشی با این نام وجود دارد.', 'error')
        finally:
            conn.close()
        return redirect(url_for('roles'))

    @app.route('/roles/<int:role_id>/delete', methods=['POST'])
    @login_required
    def delete_role(role_id):
        conn = utils.get_auth_db_connection()
        try:
            role = conn.execute('SELECT name FROM roles WHERE id = ?', (role_id,)).fetchone()
            if not role:
                flash('نقش پیدا نشد.', 'error')
                return redirect(url_for('roles'))
            if conn.execute('SELECT 1 FROM user_roles WHERE role_id = ? LIMIT 1', (role_id,)).fetchone():
                flash('این نقش به کاربران اختصاص دارد؛ ابتدا نقش کاربران را تغییر دهید.', 'error')
                return redirect(url_for('roles'))
            conn.execute('DELETE FROM role_permissions WHERE role_id = ?', (role_id,))
            conn.execute('DELETE FROM roles WHERE id = ?', (role_id,))
            conn.commit()
            flash('نقش حذف شد.', 'success')
            utils.log_action(session['user']['username'], 'حذف نقش دسترسی', role['name'])
        finally:
            conn.close()
        return redirect(url_for('roles'))

    @app.route('/get_permissions/<username>')
    @login_required
    def get_permissions_route(username):
        if not has_permission('users.assign_roles'):
            return 'Access Denied', 403
        if not _can_manage_user(username):
            return 'Access Denied', 403
        if username == 'admin' and session['user']['username'] != 'admin':
            return 'Access Denied', 403

        conn = utils.get_auth_db_connection()
        try:
            user = conn.execute(
                'SELECT permissions FROM users WHERE username = ?', (username,)
            ).fetchone()
        finally:
            conn.close()

        if not user:
            return jsonify({}), 404
        return jsonify({'permissions': json.loads(user['permissions'])})

    @app.route('/get_user_logs/<username>')
    @login_required
    def get_user_logs(username):
        current_username = session['user']['username']
        if current_username != username and not _can_manage_user(username):
            return 'Access Denied', 403
        if username == 'admin' and current_username != 'admin':
            return 'Access Denied', 403

        conn = utils.get_db_connection()
        try:
            logs = conn.execute(
                'SELECT * FROM user_logs WHERE username = ? ORDER BY timestamp DESC',
                (username,)
            ).fetchall()
        finally:
            conn.close()

        fa_logs = []
        for log in logs:
            miladi_dt = datetime.strptime(log['timestamp'], '%Y-%m-%d %H:%M:%S')
            shamsi_dt = jdatetime.datetime.fromgregorian(datetime=miladi_dt)
            fa_logs.append({
                'action': log['action'],
                'details': log['details'],
                'timestamp_fa': shamsi_dt.strftime('%Y/%m/%d %H:%M:%S')
            })
        return jsonify(fa_logs)

    @app.route('/add_user', methods=['POST'])
    @login_required
    def add_user():
        if not has_permission('users.create'):
            flash('شما به این بخش دسترسی ندارید.', 'error')
            return redirect(url_for('users'))

        username = request.form['username'].strip().lower()
        if username == 'admin':
            flash('نام کاربری admin برای حساب مدیر سیستم رزرو شده است.', 'error')
            return redirect(url_for('users'))
        name = request.form['name'].strip()
        password = request.form.get('password', '').strip()
        role = 'user'
        permissions = {}

        selected_role_ids = set()
        can_assign_roles = has_permission('users.assign_roles')
        if can_assign_roles:
            selected_role_ids = _selected_role_ids(request.form.getlist('role_ids'))
            if selected_role_ids is None:
                return 'Invalid role selection', 400
        project_ids = set()
        requested_ids = request.form.getlist('project_ids')
        allowed_ids = ({project['id'] for project in utils.list_projects()}
                       if session['user'].get('username') == 'admin'
                       else {session.get('active_project_id')})
        project_ids = {int(pid) for pid in requested_ids if pid.isdigit()} & allowed_ids
        if not project_ids:
            flash('برای کاربر دست‌کم یک پروژه انتخاب کنید.', 'error')
            return redirect(url_for('users'))

        conn = utils.get_auth_db_connection()
        try:
            conn.execute(
                'INSERT INTO users (username, name, password, role, permissions) VALUES (?, ?, ?, ?, ?)',
                (username, name, generate_password_hash(password), role, json.dumps(permissions))
            )
            _replace_user_roles(conn, username, selected_role_ids)
            conn.executemany(
                'INSERT INTO user_projects (username, project_id) VALUES (?, ?)',
                [(username, project_id) for project_id in project_ids]
            )
            conn.commit()
            flash(f"کاربر '{name}' با موفقیت اضافه شد.", 'success')
            utils.log_action(session['user']['username'], 'افزودن کاربر جدید', f'کاربر: {name}')
        except sqlite3.IntegrityError:
            flash(f"نام کاربری '{username}' قبلاً ثبت شده است.", 'error')
        finally:
            conn.close()
        return redirect(url_for('users'))

    @app.route('/delete_user', methods=['POST'])
    @login_required
    def delete_user():
        if not has_permission('users.delete'):
            flash('شما به این بخش دسترسی ندارید.', 'error')
            return redirect(url_for('users'))

        username = request.form['username']
        if not _can_manage_user(username):
            return 'Access Denied', 403
        if username == 'admin':
            flash("کاربر 'admin' قابل حذف نیست.", 'error')
            return redirect(url_for('users'))

        conn = utils.get_auth_db_connection()
        try:
            conn.execute('DELETE FROM user_projects WHERE username = ?', (username,))
            conn.execute('DELETE FROM user_roles WHERE username = ?', (username,))
            conn.execute('DELETE FROM user_permission_overrides WHERE username = ?', (username,))
            conn.execute('DELETE FROM active_sessions WHERE username = ?', (username,))
            conn.execute('DELETE FROM users WHERE username = ?', (username,))
            conn.commit()
            flash(f"کاربر '{username}' با موفقیت حذف شد.", 'success')
            utils.log_action(session['user']['username'], 'حذف کاربر', f'کاربر: {username} حذف شد.')
        finally:
            conn.close()
        return redirect(url_for('users'))

    @app.route('/edit_user', methods=['POST'])
    @login_required
    def edit_user():
        if not has_permission('users.edit'):
            flash('شما به این بخش دسترسی ندارید.', 'error')
            return redirect(url_for('users'))

        username = request.form['username']
        if username == 'admin':
            if session.get('user', {}).get('username') != 'admin':
                return 'Access Denied', 403
            password = request.form.get('password', '')
            confirmation = request.form.get('confirm_password', '')
            if not password or password != confirmation:
                flash('رمز جدید مدیر خالی است یا تکرار آن یکسان نیست.', 'error')
                return redirect(url_for('users'))

            current_session_id = session.get(LOGIN_SESSION_KEY)
            conn = utils.get_auth_db_connection()
            try:
                result = conn.execute(
                    "UPDATE users SET password = ?, must_change_password = 0 WHERE username = 'admin'",
                    (generate_password_hash(password),)
                )
                if result.rowcount != 1:
                    conn.rollback()
                    flash('حساب مدیر پیدا نشد؛ رمز تغییر نکرد.', 'error')
                    return redirect(url_for('users'))
                conn.execute(
                    'DELETE FROM active_sessions WHERE username = ? AND session_id != ?',
                    ('admin', current_session_id or '')
                )
                conn.commit()
                flash('رمز حساب مدیر با موفقیت تغییر کرد.', 'success')
                utils.log_action('admin', 'تغییر رمز حساب مدیر')
            finally:
                conn.close()
            next_stage = _initial_setup_stage()
            if next_stage == 'employer':
                return redirect(url_for('parties_directory'))
            if next_stage in {'project', 'logout'}:
                return redirect(url_for('project_contracts'))
            return redirect(url_for('users'))
        if not _can_manage_user(username):
            return 'Access Denied', 403

        name = request.form['name']
        password = request.form['password']
        can_assign_roles = has_permission('users.assign_roles')
        selected_role_ids = None
        if can_assign_roles:
            selected_role_ids = _selected_role_ids(request.form.getlist('role_ids'))
            if selected_role_ids is None:
                return 'Invalid role selection', 400
        project_ids = set()
        requested_ids = request.form.getlist('project_ids')
        allowed_ids = ({project['id'] for project in utils.list_projects()}
                       if session['user'].get('username') == 'admin'
                       else {session.get('active_project_id')})
        project_ids = {int(pid) for pid in requested_ids if pid.isdigit()} & allowed_ids
        project_ids |= set(utils.get_user_project_ids(username)) - allowed_ids
        if not project_ids:
            flash('برای کاربر دست‌کم یک پروژه انتخاب کنید.', 'error')
            return redirect(url_for('users'))
        conn = utils.get_auth_db_connection()
        try:
            existing_user = conn.execute('SELECT username FROM users WHERE username = ?', (username,)).fetchone()
            if not existing_user:
                flash('کاربر پیدا نشد.', 'error')
                return redirect(url_for('users'))

            if password:
                conn.execute(
                    "UPDATE users SET name = ?, password = ?, role = 'user' WHERE username = ?",
                    (name, generate_password_hash(password), username)
                )
            else:
                conn.execute(
                    "UPDATE users SET name = ?, role = 'user' WHERE username = ?",
                    (name, username)
                )
            if can_assign_roles:
                _replace_user_roles(conn, username, selected_role_ids)
            conn.execute('DELETE FROM user_projects WHERE username = ?', (username,))
            conn.executemany(
                'INSERT INTO user_projects (username, project_id) VALUES (?, ?)',
                [(username, project_id) for project_id in project_ids]
            )
            conn.commit()
            flash(f"اطلاعات کاربر '{name}' با موفقیت ویرایش شد.", 'success')
            utils.log_action(session['user']['username'], 'ویرایش کاربر', f'اطلاعات کاربر {name} ویرایش شد.')
        finally:
            conn.close()
        return redirect(url_for('users'))

    @app.route('/update_permissions', methods=['POST'])
    @login_required
    def update_permissions():
        abort(410, description='تغییر دسترسی کاربران از طریق نقش‌ها انجام می‌شود.')
