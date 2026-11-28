from datetime import datetime, timedelta
import math
import secrets
import jdatetime
import sqlite3
import os
from flask import flash, jsonify, redirect, render_template, request, session, url_for
import auth
import utils


PARTY_TYPES = [
    ('company', 'شخص حقوقی / شرکت'), ('person', 'شخص حقیقی'), ('employer', 'کارفرما'),
    ('manager_project', 'مدیر پروژه'), ('other', 'سایر')
]
CONTRACT_TYPES = [
    ('lump_sum', 'سرجمع'), ('cost_plus', 'مدیریت پیمان'),
    ('unit_price', 'آیتمی (فهرست‌بهایی)')
]
SECONDARY_CONTRACT_TYPES = [
    ('cost_plus', 'سایر قراردادها'),
    ('lump_sum', 'سرجمع'),
    ('unit_price', 'آیتمی (فهرست‌بهایی)'),
]
DEFAULT_SECONDARY_SCOPE = 'محدوده اختیارات و تعهدات پیمانکار مطابق نقشه ها و اسناد اجرایی کارفرما، نشریات و ضوابط اجرایی نظام مهندسی و وزارت راه و شهرسازی و دستور کارهای ارائه شده توسط مدیر پروژه/سرپرست کارگاه در خصوص عملیات مترتب بر موضوع پیمان میباشد.'
DEFAULT_SECONDARY_PAYMENT_TERMS = '70 درصد از هر مرحله اجرا و تحویل عملیات اجرایی موضوع پیمان در آخرین روز از هفته منتهی به اتمام عملیات و مابقی پس از تایید مدیر پروژه/سرپرست کارگاه و دستگاه نظارت ظرف مدت حداکثر 10 روز از تایید عملیات قابل پرداخت خواهد بود'
DEFAULT_SECONDARY_NOTES = 'طرفین با امضا این قرارداد کلیه خیارات از جمله خیار غبن ولو فاحش را از خود سلب مینمایند.'


def _remove_secondary_viewer_account(conn, username):
    for table in ('secondary_contract_viewers', 'active_sessions', 'user_projects', 'user_roles', 'user_permission_overrides'):
        conn.execute(f'DELETE FROM {table} WHERE username=?', (username,))
    conn.execute('DELETE FROM users WHERE username=?', (username,))


def _ensure_secondary_contract_viewer(project_conn, project_id, party_id, party_name, previous_contract):
    """Create or reuse a project-scoped, read-only account for one counterparty."""
    master = utils.get_auth_db_connection()
    created_username = None
    try:
        viewer = master.execute(
            'SELECT username FROM secondary_contract_viewers WHERE party_id=? AND project_id=?',
            (party_id, project_id)
        ).fetchone()
        if previous_contract and previous_contract.get('status') == 'completed':
            if viewer:
                _remove_secondary_viewer_account(master, viewer['username'])
            viewer = None

        password = None
        username = viewer['username'] if viewer else None
        if username:
            prior = project_conn.execute(
                '''SELECT viewer_password FROM secondary_contracts
                   WHERE party_id=? AND viewer_username=? AND viewer_password IS NOT NULL
                   ORDER BY id DESC LIMIT 1''', (party_id, username)
            ).fetchone()
            password = prior['viewer_password'] if prior else None
            if not master.execute('SELECT 1 FROM users WHERE username=?', (username,)).fetchone():
                username = None
        if not username and previous_contract and previous_contract.get('viewer_username'):
            legacy_username = previous_contract['viewer_username']
            if master.execute('SELECT 1 FROM users WHERE username=?', (legacy_username,)).fetchone():
                _remove_secondary_viewer_account(master, legacy_username)

        if not username:
            username = 'party_' + secrets.token_hex(5)
            while master.execute('SELECT 1 FROM users WHERE username=?', (username,)).fetchone():
                username = 'party_' + secrets.token_hex(5)
            password = secrets.token_urlsafe(10)
            master.execute(
                '''INSERT INTO users (username, name, password, role, permissions, must_change_password)
                   VALUES (?, ?, ?, 'user', '{}', 0)''',
                (username, party_name, auth.generate_password_hash(password))
            )
            created_username = username
        elif not password:
            password = secrets.token_urlsafe(10)
            master.execute('UPDATE users SET password=? WHERE username=?',
                           (auth.generate_password_hash(password), username))

        master.execute('DELETE FROM user_projects WHERE username=?', (username,))
        master.execute('INSERT OR IGNORE INTO user_projects(username,project_id) VALUES (?,?)',
                       (username, project_id))
        master.execute('DELETE FROM user_roles WHERE username=?', (username,))
        master.execute('DELETE FROM user_permission_overrides WHERE username=?', (username,))
        master.execute(
            '''INSERT INTO user_permission_overrides(username,permission_code,effect)
               VALUES (?, 'secondary_contracts.view', 'allow')
               ON CONFLICT(username,permission_code) DO UPDATE SET effect='allow' ''',
            (username,)
        )
        master.execute(
            '''INSERT INTO secondary_contract_viewers(username,party_id,project_id,created_at)
               VALUES (?,?,?,?)
               ON CONFLICT(party_id,project_id) DO UPDATE SET username=excluded.username''',
            (username, party_id, project_id, datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        )
        master.commit()
        return username, password, created_username
    except Exception:
        master.rollback()
        raise
    finally:
        master.close()
PERSIAN_DIGITS = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')
PERSIAN_ONES = ['', 'یک', 'دو', 'سه', 'چهار', 'پنج', 'شش', 'هفت', 'هشت', 'نه', 'ده', 'یازده', 'دوازده', 'سیزده', 'چهارده', 'پانزده', 'شانزده', 'هفده', 'هجده', 'نوزده']
PERSIAN_TENS = {20: 'بیست', 30: 'سی', 40: 'چهل', 50: 'پنجاه', 60: 'شصت', 70: 'هفتاد', 80: 'هشتاد', 90: 'نود'}
PERSIAN_HUNDREDS = {100: 'صد', 200: 'دویست', 300: 'سیصد', 400: 'چهارصد', 500: 'پانصد', 600: 'ششصد', 700: 'هفتصد', 800: 'هشتصد', 900: 'نهصد'}
PERSIAN_SCALES = ['', 'هزار', 'میلیون', 'میلیارد', 'تریلیون']
CONTRACT_STATUSES = [
    ('draft', 'پیش‌نویس'), ('active', 'فعال'), ('suspended', 'متوقف'),
    ('completed', 'خاتمه‌یافته')
]


def _number(value):
    value = (value or '').strip().translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789'))
    value = value.replace(',', '').replace('٬', '').replace('٫', '.')
    return float(value) if value else None


def _under_thousand_words(number):
    parts = []
    hundreds = number // 100 * 100
    remainder = number % 100
    if hundreds:
        parts.append(PERSIAN_HUNDREDS[hundreds])
    if remainder:
        if remainder < 20:
            parts.append(PERSIAN_ONES[remainder])
        else:
            tens = remainder // 10 * 10
            parts.append(PERSIAN_TENS[tens])
            if remainder % 10:
                parts.append(PERSIAN_ONES[remainder % 10])
    return ' و '.join(parts)


def _number_to_persian_words(value):
    number = int(round(float(value or 0)))
    if number == 0:
        return 'صفر'
    if number < 0:
        return 'منفی ' + _number_to_persian_words(-number)
    groups = []
    scale = 0
    while number:
        group = number % 1000
        if group:
            words = _under_thousand_words(group)
            if scale:
                words += ' ' + PERSIAN_SCALES[scale]
            groups.append(words)
        number //= 1000
        scale += 1
    return ' و '.join(reversed(groups))


def _jalali_date_to_words(value):
    if not value:
        return ''
    date = _parse_jalali_date(value)
    day_ordinals = {
        1: 'اول', 2: 'دوم', 3: 'سوم', 4: 'چهارم', 5: 'پنجم', 6: 'ششم',
        7: 'هفتم', 8: 'هشتم', 9: 'نهم', 10: 'دهم', 11: 'یازدهم', 12: 'دوازدهم',
        13: 'سیزدهم', 14: 'چهاردهم', 15: 'پانزدهم', 16: 'شانزدهم', 17: 'هفدهم',
        18: 'هجدهم', 19: 'نوزدهم', 20: 'بیستم', 30: 'سی‌ام'
    }
    day = day_ordinals.get(date.day)
    if day is None:
        tens = date.day // 10 * 10
        ones = date.day % 10
        tens_word = 'بیست' if tens == 20 else 'سی'
        day = f'{tens_word} و {day_ordinals[ones]}'
    month_names = ('فروردین', 'اردیبهشت', 'خرداد', 'تیر', 'مرداد', 'شهریور',
                   'مهر', 'آبان', 'آذر', 'دی', 'بهمن', 'اسفند')
    return f'{day} {month_names[date.month - 1]} سال {str(date.year).translate(PERSIAN_DIGITS)}'


def _jalali_to_iso(value):
    value = (value or '').strip()
    if not value:
        return None
    value = value.translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789'))
    parts = value.replace('-', '/').replace('.', '/').split('/')
    if len(parts) != 3:
        raise ValueError('تاریخ را به شکل شمسی مانند ۱۴۰۵/۰۱/۰۱ وارد کنید.')
    try:
        return jdatetime.date(*(int(part) for part in parts)).togregorian().isoformat()
    except (TypeError, ValueError):
        raise ValueError('تاریخ شمسی واردشده معتبر نیست.')


def _parse_jalali_date(value):
    value = (value or '').strip().translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789'))
    parts = value.replace('-', '/').replace('.', '/').split('/')
    if len(parts) != 3:
        raise ValueError('تاریخ را به شکل شمسی مانند ۱۴۰۵/۰۱/۰۱ وارد کنید.')
    try:
        return jdatetime.date(*(int(part) for part in parts))
    except (TypeError, ValueError):
        raise ValueError('تاریخ شمسی واردشده معتبر نیست.')


def _jalali_add_months(start, months):
    month_index = start.year * 12 + start.month - 1 + months
    year, month = divmod(month_index, 12)
    month += 1
    day = start.day
    while day > 0:
        try:
            return jdatetime.date(year, month, day)
        except ValueError:
            day -= 1
    raise ValueError('محاسبهٔ تاریخ پایان ممکن نیست.')


def _jalali_months_ceil(start, end):
    if end < start:
        raise ValueError('تاریخ پایان باید پس از تاریخ شروع باشد.')
    months = (end.year - start.year) * 12 + end.month - start.month
    if end.day > start.day:
        months += 1
    return months


def _iso_to_jalali(value):
    if not value:
        return ''
    try:
        return jdatetime.date.fromgregorian(date=datetime.strptime(value[:10], '%Y-%m-%d').date()).strftime('%Y/%m/%d')
    except (TypeError, ValueError):
        return value


def _party_visibility_context():
    """Return the shared party list filtered by employer-project access."""
    user = session.get('user') or {}
    all_projects = [dict(project) for project in utils.list_projects()]
    if user.get('username') == 'admin':
        allowed_projects = [p for p in all_projects if not p.get('deletion_token')]
    else:
        allowed_ids = set(utils.get_user_project_ids(user.get('username', '')))
        allowed_projects = [p for p in all_projects if p['id'] in allowed_ids and not p.get('deletion_token')]

    master = utils.get_auth_db_connection()
    try:
        party_rows = [dict(row) for row in master.execute('SELECT * FROM parties ORDER BY is_active DESC, name COLLATE NOCASE').fetchall()]
    finally:
        master.close()
    ids_by_name = {}
    for party in party_rows:
        ids_by_name.setdefault(party['name'].strip().casefold(), set()).add(party['id'])

    all_employer_ids, all_employer_names = set(), set()
    visible_employer_ids, visible_employer_names = set(), set()
    projects_by_employer_id, projects_by_employer_name = {}, {}
    allowed_ids = {p['id'] for p in allowed_projects}
    master = utils.get_auth_db_connection()
    try:
        mapped_rows = master.execute('SELECT party_id,project_id FROM party_projects').fetchall()
    finally:
        master.close()
    project_names = {p['id']: p['name'] for p in all_projects}
    for link in mapped_rows:
        party_id, project_id = link['party_id'], link['project_id']
        all_employer_ids.add(party_id)
        projects_by_employer_id.setdefault(party_id, {})[project_id] = project_names.get(project_id, str(project_id))
        if project_id in allowed_ids:
            visible_employer_ids.add(party_id)
    for project in all_projects:
        db_path = utils.get_project_db_path(project['id'])
        if project['id'] != 1 and not os.path.isfile(db_path):
            continue
        try:
            conn = utils.get_db_connection(project['id'])
            try:
                contracts = conn.execute('SELECT employer_party_id, employer_name FROM project_contracts').fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            continue
        for contract in contracts:
            party_id = contract['employer_party_id']
            employer_name = (contract['employer_name'] or '').strip()
            name_key = employer_name.casefold()
            if party_id is None and name_key:
                matches = ids_by_name.get(name_key, set())
                party_ids = set(matches)
            else:
                party_ids = {party_id} if party_id is not None else set()
            if party_ids:
                all_employer_ids.update(party_ids)
                if project['id'] in allowed_ids:
                    visible_employer_ids.update(party_ids)
                for current_id in party_ids:
                    projects_by_employer_id.setdefault(current_id, {})[project['id']] = project['name']
            elif name_key:
                all_employer_names.add(name_key)
                if project['id'] in allowed_ids:
                    visible_employer_names.add(name_key)
                projects_by_employer_name.setdefault(name_key, {})[project['id']] = project['name']

    visible_parties = []
    is_admin = user.get('username') == 'admin'
    for party in party_rows:
        party_id = party['id']
        name_key = party['name'].strip().casefold()
        is_employer = party['party_type'] == 'employer' or party_id in all_employer_ids or name_key in all_employer_names
        if is_employer and not is_admin and party_id not in visible_employer_ids and name_key not in visible_employer_names:
            continue
        party['is_employer'] = is_employer
        party['display_party_type'] = 'employer' if is_employer else party['party_type']
        linked_projects = projects_by_employer_id.get(party_id, {})
        if is_admin:
            party['employer_projects'] = [name for _, name in sorted(linked_projects.items())]
            party['employer_project_ids'] = sorted(linked_projects)
            if not party['employer_projects']:
                party['employer_projects'] = [name for _, name in sorted(projects_by_employer_name.get(name_key, {}).items())]
        else:
            party['employer_projects'] = [name for pid, name in sorted(linked_projects.items()) if pid in allowed_ids]
            party['employer_project_ids'] = [pid for pid in sorted(linked_projects) if pid in allowed_ids]
            party['employer_projects'] += [name for pid, name in sorted(projects_by_employer_name.get(name_key, {}).items()) if pid in allowed_ids]
        visible_parties.append(party)
    return visible_parties


def init_business_routes(app):
    @app.route('/parties', methods=['GET', 'POST'])
    @auth.login_required
    def parties_directory():
        if request.method == 'POST':
            party_id = request.form.get('party_id', type=int)
            action = request.form.get('action', 'save')
            visible_party_ids = {party['id'] for party in _party_visibility_context()}
            if party_id and party_id not in visible_party_ids:
                return 'Not Found', 404
            if action == 'delete':
                if not party_id:
                    return 'درخواست حذف معتبر نیست.', 400
                if not auth.has_permission('parties.delete'):
                    return 'Access Denied', 403
                master = utils.get_auth_db_connection()
                try:
                    party = master.execute('SELECT name FROM parties WHERE id=?', (party_id,)).fetchone()
                    if not party:
                        return 'Not Found', 404
                    # Preserve historical text while removing references to the
                    # deleted shared-directory record in project databases.
                    for project in utils.list_projects():
                        db_path = utils.get_project_db_path(project['id'])
                        if project['id'] != 1 and not os.path.isfile(db_path):
                            continue
                        try:
                            project_conn = utils.get_db_connection(project['id'])
                            try:
                                project_conn.execute('BEGIN IMMEDIATE')
                                for table, column in (
                                    ('project_contracts', 'employer_party_id'),
                                    ('secondary_contracts', 'party_id'),
                                    ('execution_records', 'party_id'),
                                    ('project_costs', 'party_id'),
                                    ('petty_cash', 'source_party_id'),
                                ):
                                    columns = {row['name'] for row in project_conn.execute(f'PRAGMA table_info({table})')}
                                    if column in columns:
                                        project_conn.execute(f'UPDATE {table} SET {column}=NULL WHERE {column}=?', (party_id,))
                                project_conn.commit()
                            finally:
                                project_conn.close()
                        except sqlite3.Error:
                            raise
                    master.execute('DELETE FROM party_projects WHERE party_id=?', (party_id,))
                    master.execute('DELETE FROM parties WHERE id=?', (party_id,))
                    master.commit()
                    utils.log_action(session['user']['username'], 'حذف متعامل', party['name'])
                    flash('متعامل از فهرست حذف شد؛ اطلاعات تاریخی پروژه حفظ شد.', 'success')
                finally:
                    master.close()
                return redirect(url_for('parties_directory'))
            if party_id and not auth.has_permission('parties.edit'):
                return 'Access Denied', 403
            name = request.form.get('name', '').strip()
            party_type = request.form.get('party_type', 'other')
            if not name or party_type not in {item[0] for item in PARTY_TYPES}:
                flash('نام و نوع متعامل را درست وارد کنید.', 'error')
                return redirect(url_for('parties_directory'))
            selected_project_ids = {int(v) for v in request.form.getlist('project_ids') if str(v).isdigit()}
            if party_type == 'employer':
                initial_employer_stage = (
                    session.get('user', {}).get('username') == 'admin'
                    and auth._initial_setup_stage() == 'employer'
                    and not party_id
                )
                if not selected_project_ids and not initial_employer_stage:
                    flash('برای ثبت کارفرما، دست‌کم یک پروژه را انتخاب کنید.', 'error')
                    return redirect(url_for('parties_directory'))
                if session['user']['username'] != 'admin':
                    allowed_project_ids = set(utils.get_user_project_ids(session['user']['username']))
                    if not selected_project_ids.issubset(allowed_project_ids):
                        return 'Access Denied', 403
            else:
                selected_project_ids = set()
            master_check = utils.get_auth_db_connection()
            try:
                duplicate = master_check.execute(
                    'SELECT id FROM parties WHERE name=? COLLATE NOCASE AND id<>COALESCE(?, -1) LIMIT 1',
                    (name, party_id)
                ).fetchone()
                if duplicate:
                    message = 'این نام تکراری است یا متعامل با این نام از قبل ثبت شده است.' if duplicate['id'] in visible_party_ids else 'این نام تکراری است یا در دسترس شما نیست.'
                    flash(message, 'error')
                    return redirect(url_for('parties_directory'))
            finally:
                master_check.close()
            values = (
                name, party_type, request.form.get('specialties', '').strip(),
                request.form.get('national_id', '').strip(), request.form.get('phone', '').strip(), request.form.get('email', '').strip(),
                request.form.get('address', '').strip(), request.form.get('notes', '').strip(),
                int(request.form.get('is_active') == '1')
            )
            conn = utils.get_auth_db_connection()
            try:
                if party_id:
                    changed = conn.execute('''UPDATE parties SET name=?, party_type=?, specialties=?, national_id=?, phone=?, email=?, address=?, notes=?, is_active=?, updated_at=? WHERE id=?''',
                        (*values, datetime.now().strftime('%Y-%m-%d %H:%M:%S'), party_id)).rowcount
                    if not changed:
                        flash('متعامل پیدا نشد.', 'error')
                        return redirect(url_for('parties_directory'))
                    message = 'اطلاعات متعامل ویرایش شد.'
                    action = 'ویرایش متعامل'
                else:
                    conn.execute('''INSERT INTO parties (name, party_type, specialties, national_id, phone, email, address, notes, is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                        (*values, datetime.now().strftime('%Y-%m-%d %H:%M:%S'), datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
                    message = 'متعامل جدید ثبت شد.'
                    action = 'ثبت متعامل'
                    party_id = conn.execute('SELECT last_insert_rowid()').fetchone()[0]
                if party_type == 'employer':
                    if session['user']['username'] == 'admin':
                        conn.execute('DELETE FROM party_projects WHERE party_id=?', (party_id,))
                    else:
                        accessible = tuple(utils.get_user_project_ids(session['user']['username']))
                        if accessible:
                            marks = ','.join('?' for _ in accessible)
                            conn.execute(f'DELETE FROM party_projects WHERE party_id=? AND project_id IN ({marks})', (party_id, *accessible))
                    conn.executemany('INSERT OR IGNORE INTO party_projects (party_id,project_id,created_at) VALUES (?,?,?)',
                        [(party_id, pid, datetime.now().strftime('%Y-%m-%d %H:%M:%S')) for pid in selected_project_ids])
                else:
                    accessible = tuple(utils.get_user_project_ids(session['user']['username']))
                    if session['user']['username'] == 'admin':
                        conn.execute('DELETE FROM party_projects WHERE party_id=?', (party_id,))
                    elif accessible:
                        marks = ','.join('?' for _ in accessible)
                        conn.execute(f'DELETE FROM party_projects WHERE party_id=? AND project_id IN ({marks})', (party_id, *accessible))
                conn.commit()
                utils.log_action(session['user']['username'], action, name)
                flash(message, 'success')
            except sqlite3.IntegrityError:
                conn.rollback()
                flash('کد ملی یا شناسهٔ ثبت‌شده برای متعامل دیگری استفاده شده است.', 'error')
            finally:
                conn.close()
            if session.get('user', {}).get('username') == 'admin' and auth._initial_setup_stage() == 'project':
                return redirect(url_for('project_contracts'))
            return redirect(url_for('parties_directory'))

        parties = _party_visibility_context()
        projects = [dict(project) for project in utils.list_projects()]
        if session['user']['username'] != 'admin':
            allowed_ids = set(utils.get_user_project_ids(session['user']['username']))
            projects = [project for project in projects if project['id'] in allowed_ids and not project.get('deletion_token')]
        else:
            projects = [project for project in projects if not project.get('deletion_token')]
        return render_template('parties.html', parties=parties, party_types=PARTY_TYPES, project_choices=projects)

    @app.route('/project_contracts/calculate-period', methods=['POST'])
    @auth.login_required
    def calculate_project_contract_period():
        if not any(auth.has_permission(permission) for permission in (
            'contracts.view', 'secondary_contracts.view', 'secondary_contracts.create', 'secondary_contracts.edit'
        )):
            return jsonify({'error': 'دسترسی مشاهدهٔ قرارداد اصلی را ندارید.'}), 403
        data = request.get_json(silent=True) or {}
        try:
            start = _parse_jalali_date(data.get('start_date'))
            if data.get('mode') == 'duration_days':
                duration_text = str(data.get('duration_days', '')).strip().translate(
                    str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')
                )
                duration = int(duration_text)
                if duration <= 0:
                    raise ValueError('مدت باید تعداد روزی صحیح و بیشتر از صفر باشد.')
                end = jdatetime.date.fromgregorian(date=start.togregorian() + timedelta(days=duration))
                return jsonify({'end_date': end.strftime('%Y/%m/%d'), 'duration_days': duration})
            if data.get('mode') == 'duration':
                duration_text = str(data.get('duration', '')).strip().translate(
                    str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')
                )
                duration = int(duration_text)
                if duration < 0:
                    raise ValueError('مدت قرارداد نمی‌تواند منفی باشد.')
                end = _jalali_add_months(start, duration)
                return jsonify({'end_date': end.strftime('%Y/%m/%d'), 'duration': duration})

            if data.get('mode') == 'end_date':
                end = _parse_jalali_date(data.get('end_date'))
                duration = _jalali_months_ceil(start, end)
                return jsonify({'duration': duration})
            raise ValueError('درخواست محاسبهٔ تاریخ معتبر نیست.')
        except (TypeError, ValueError) as error:
            return jsonify({'error': str(error)}), 400

    @app.route('/project_contracts', methods=['GET', 'POST'])
    @auth.login_required
    def project_contracts():
        setup_stage = (
            auth._initial_setup_stage()
            if session.get('user', {}).get('username') == 'admin' else None
        )
        project_id = request.values.get('project_id', type=int) or session.get('active_project_id')
        if setup_stage == 'project':
            project_id = None
        elif setup_stage == 'logout' and not project_id:
            first_project = next(
                (item for item in utils.list_projects() if not item.get('deletion_token')),
                None
            )
            project_id = first_project['id'] if first_project else None
        assigned = utils.get_user_project_ids(session['user']['username'])
        if session['user']['username'] != 'admin' and project_id not in assigned:
            return 'Access Denied', 403
        if not project_id and setup_stage != 'project':
            return redirect(url_for('select_project'))
        if request.method == 'POST' and request.form.get('action') == 'create_project':
            if not auth.has_permission('projects.create') or not auth.has_permission('contracts.create'):
                return 'Access Denied', 403
            try:
                name = request.form.get('name','').strip()
                employer_party_id = request.form.get('employer_party_id', type=int)
                if setup_stage == 'project':
                    master = utils.get_auth_db_connection()
                    try:
                        employer_record = master.execute(
                            "SELECT id,name FROM parties WHERE id=? AND party_type='employer' AND is_active=1",
                            (employer_party_id,)
                        ).fetchone()
                    finally:
                        master.close()
                    if not employer_record:
                        raise ValueError('یک کارفرمای فعال از فهرست انتخاب کنید.')
                    employer = employer_record['name']
                else:
                    employer = request.form.get('employer_name','').strip() or None
                start = _jalali_to_iso(request.form.get('start_date'))
                duration = request.form.get('contract_duration_months', type=int)
                end = _jalali_to_iso(request.form.get('end_date'))
                if start and end:
                    if end < start:
                        raise ValueError('تاریخ پایان باید پس از تاریخ شروع باشد.')
                    start_jalali = jdatetime.date.fromgregorian(date=datetime.strptime(start, '%Y-%m-%d').date())
                    end_jalali = jdatetime.date.fromgregorian(date=datetime.strptime(end, '%Y-%m-%d').date())
                    duration = _jalali_months_ceil(start_jalali, end_jalali)
                estimate = _number(request.form.get('estimate_amount'))
                manager_pct = _number(request.form.get('manager_percentage'))
                if duration is not None and duration < 0 or estimate is not None and estimate < 0 or manager_pct is None or not 0 <= manager_pct <= 100:
                    raise ValueError('مدت، برآورد یا درصد مدیر معتبر نیست.')
                new_id = utils.create_project(name, employer, start, duration, estimate, manager_pct)
                if setup_stage == 'project':
                    master = utils.get_auth_db_connection()
                    try:
                        master.execute(
                            'INSERT OR IGNORE INTO party_projects (party_id,project_id,created_at) VALUES (?,?,?)',
                            (employer_party_id, new_id, datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
                        )
                        master.commit()
                    finally:
                        master.close()
                if session['user']['username'] != 'admin':
                    master = utils.get_auth_db_connection()
                    try:
                        master.execute('INSERT OR IGNORE INTO user_projects(username,project_id) VALUES (?,?)', (session['user']['username'],new_id)); master.commit()
                    finally: master.close()
                session['active_project_id'] = new_id; session['active_project_name'] = name
                if setup_stage == 'project':
                    flash('پروژهٔ اول با کارفرمای انتخاب‌شده ساخته شد. برای فعال‌شدن سایت، یک‌بار خارج شوید.', 'success')
                    return redirect(url_for('project_contracts', project_id=new_id))
                flash('پروژه ساخته شد؛ اکنون قرارداد اصلی آن را تکمیل کنید.', 'success')
                return redirect(url_for('project_contracts'))
            except (ValueError, sqlite3.IntegrityError) as error:
                flash(str(error) if isinstance(error, ValueError) else 'نام پروژه تکراری است.', 'error')
                return redirect(url_for('project_contracts'))
        if setup_stage == 'project':
            master = utils.get_auth_db_connection()
            try:
                setup_employers = [dict(row) for row in master.execute(
                    "SELECT id,name FROM parties WHERE party_type='employer' AND is_active=1 ORDER BY name COLLATE NOCASE"
                ).fetchall()]
            finally:
                master.close()
            return render_template(
                'project_contracts.html', initial_setup_stage='project',
                setup_employers=setup_employers
            )
        if setup_stage == 'logout':
            return render_template('project_contracts.html', initial_setup_stage='logout')
        conn = utils.get_db_connection(project_id)
        if request.method == 'POST':
            if request.form.get('action') == 'delete_contract':
                if not auth.has_permission('secondary_contracts.delete'):
                    conn.close()
                    return 'Access Denied', 403
                contract_id = request.form.get('contract_id', type=int)
                try:
                    contract = conn.execute(
                        'SELECT party_name, subject FROM secondary_contracts WHERE id=?',
                        (contract_id,)
                    ).fetchone()
                    if not contract:
                        raise ValueError('قرارداد پیدا نشد.')
                    has_costs = conn.execute(
                        'SELECT 1 FROM petty_cash WHERE secondary_contract_id=? LIMIT 1',
                        (contract_id,)
                    ).fetchone()
                    if has_costs:
                        raise ValueError('این قرارداد هزینهٔ ثبت‌شده دارد؛ برای حفظ سوابق مالی قابل حذف نیست.')
                    conn.execute('BEGIN IMMEDIATE')
                    conn.execute('DELETE FROM secondary_contract_wbs WHERE contract_id=?', (contract_id,))
                    conn.execute('DELETE FROM secondary_contract_estimate_items WHERE contract_id=?', (contract_id,))
                    conn.execute('DELETE FROM secondary_contracts WHERE id=?', (contract_id,))
                    conn.commit()
                    utils.log_action(session['user']['username'], 'حذف قرارداد فرعی', f"{contract['party_name']} — {contract['subject']}")
                    flash('قرارداد فرعی حذف شد.', 'success')
                except (ValueError, sqlite3.IntegrityError) as error:
                    conn.rollback()
                    flash(str(error), 'error')
                finally:
                    conn.close()
                return redirect(url_for('secondary_contracts'))
            contract_id = request.form.get('contract_id', type=int)
            permission = 'contracts.edit' if contract_id else 'contracts.create'
            if not auth.has_permission(permission):
                conn.close()
                return 'Access Denied', 403
            contract_type = request.form.get('contract_type', 'lump_sum')
            status = request.form.get('status', 'draft')
            try:
                if contract_type not in {item[0] for item in CONTRACT_TYPES}:
                    raise ValueError('نوع قرارداد معتبر نیست.')
                if status not in {item[0] for item in CONTRACT_STATUSES}:
                    raise ValueError('وضعیت قرارداد معتبر نیست.')
                amount_text = request.form.get('amount', '').strip().replace(',', '')
                amount = _number(amount_text)
                estimate = _number(request.form.get('estimate_amount'))
                duration = request.form.get('contract_duration_months', type=int)
                manager_pct = _number(request.form.get('manager_percentage'))
                if estimate is not None and estimate < 0 or duration is not None and duration < 0 or manager_pct is None or not 0 <= manager_pct <= 100:
                    raise ValueError('برآورد یا مدت معتبر نیست و درصد مدیر باید بین صفر تا صد باشد.')
                retention_text = request.form.get('retention_percent', '').strip()
                retention = _number(retention_text) or 0
                if amount is not None and amount < 0 or not 0 <= retention <= 100:
                    raise ValueError('مبلغ نمی‌تواند منفی باشد و درصد کسور باید بین صفر تا ۱۰۰ باشد.')
                party_id = request.form.get('employer_party_id', type=int)
                manager_party_id = request.form.get('manager_party_id', type=int)
                employer = None
                if party_id and party_id not in {party['id'] for party in _party_visibility_context()}:
                    raise ValueError('کارفرمای انتخاب‌شده در فهرست مجاز شما نیست.')
                if party_id:
                    master = utils.get_auth_db_connection()
                    try:
                        employer = master.execute('SELECT id,name,party_type FROM parties WHERE id=? AND is_active=1', (party_id,)).fetchone()
                    finally:
                        master.close()
                    if not employer:
                        raise ValueError('کارفرمای انتخاب‌شده پیدا نشد یا غیرفعال است.')
                    if employer['party_type'] == 'manager_project':
                        raise ValueError('متعامل مدیر پروژه را در فیلد مدیر پروژه انتخاب کنید، نه فهرست کارفرما.')
                    master = utils.get_auth_db_connection()
                    try:
                        master.execute("UPDATE parties SET party_type='employer',updated_at=? WHERE id=?", (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), party_id))
                        master.commit()
                    finally:
                        master.close()
                elif not request.form.get('employer_name', '').strip():
                    raise ValueError('کارفرما را از فهرست انتخاب کنید یا نام او را وارد کنید.')
                else:
                    employer_name = request.form.get('employer_name', '').strip()
                    master = utils.get_auth_db_connection()
                    try:
                        party = master.execute('SELECT id,name FROM parties WHERE name=? COLLATE NOCASE ORDER BY id LIMIT 1', (employer_name,)).fetchone()
                        if party:
                            if party['id'] not in {item['id'] for item in _party_visibility_context()}:
                                raise ValueError('کارفرمایی با این نام در دسترس شما نیست.')
                            party_id = party['id']; employer = party
                            master.execute("UPDATE parties SET party_type='employer',updated_at=? WHERE id=?",(datetime.now().strftime('%Y-%m-%d %H:%M:%S'),party_id))
                            master.commit()
                        else:
                            now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                            cur = master.execute("INSERT INTO parties (name,party_type,is_active,created_at,updated_at) VALUES (?,'employer',1,?,?)",(employer_name,now,now))
                            master.commit(); party_id = cur.lastrowid
                            employer = {'name': employer_name}
                    finally:
                        master.close()
                manager_party = None
                if manager_party_id:
                    master = utils.get_auth_db_connection()
                    try:
                        manager_party = master.execute(
                            "SELECT id,name FROM parties WHERE id=? AND party_type='manager_project' AND is_active=1",
                            (manager_party_id,)
                        ).fetchone()
                    finally:
                        master.close()
                    if not manager_party:
                        raise ValueError('مدیر پروژهٔ انتخاب‌شده فعال نیست یا نوع متعامل او مدیر پروژه نیست.')
                contract_no = request.form.get('contract_no', '').strip() or None
                subject = request.form.get('subject', '').strip()
                if not subject:
                    raise ValueError('موضوع قرارداد را وارد کنید.')
                start_iso = _jalali_to_iso(request.form.get('start_date'))
                end_iso = _jalali_to_iso(request.form.get('end_date'))
                if start_iso and end_iso and end_iso < start_iso:
                    raise ValueError('تاریخ پایان قرارداد باید پس از تاریخ شروع باشد.')
                if start_iso and end_iso:
                    start_jalali = jdatetime.date.fromgregorian(date=datetime.strptime(start_iso, '%Y-%m-%d').date())
                    end_jalali = jdatetime.date.fromgregorian(date=datetime.strptime(end_iso, '%Y-%m-%d').date())
                    duration = _jalali_months_ceil(start_jalali, end_jalali)
                values = (
                    contract_no, contract_type, party_id, manager_party_id, employer['name'] if employer else request.form.get('employer_name', '').strip(),
                    subject, amount, estimate, duration, manager_pct, start_iso, end_iso,
                    request.form.get('payment_terms', '').strip(), retention, status,
                    request.form.get('notes', '').strip(), datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                )
                if contract_id:
                    changed = conn.execute('''UPDATE project_contracts SET contract_no=?, contract_type=?, employer_party_id=?, manager_party_id=?, employer_name=?, subject=?, amount=?, estimate_amount=?, contract_duration_months=?, manager_percentage=?, start_date=?, end_date=?, payment_terms=?, retention_percent=?, status=?, notes=?, updated_at=? WHERE id=?''', (*values, contract_id)).rowcount
                    if not changed:
                        raise ValueError('قرارداد برای ویرایش پیدا نشد.')
                    message = 'قرارداد ویرایش شد.'
                    action = 'ویرایش قرارداد اصلی'
                else:
                    if conn.execute('SELECT 1 FROM project_contracts LIMIT 1').fetchone():
                        raise ValueError('برای این پروژه قرارداد اصلی ثبت شده است؛ همان قرارداد را ویرایش کنید.')
                    conn.execute('''INSERT INTO project_contracts (contract_no, contract_type, employer_party_id, manager_party_id, employer_name, subject, amount, estimate_amount, contract_duration_months, manager_percentage, start_date, end_date, payment_terms, retention_percent, status, notes, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', (*values[:-1], values[-1], values[-1]))
                    message = 'قرارداد اصلی ثبت شد.'
                    action = 'ثبت قرارداد اصلی'
                conn.commit()
                registry = utils.get_auth_db_connection()
                try:
                    registry.execute('UPDATE projects SET name=?, employer_name=?, start_date=?, contract_duration_months=?, estimate_amount=?, manager_percentage=? WHERE id=?',
                        (subject, values[4] or None, start_iso, duration, estimate, manager_pct, project_id))
                    if party_id:
                        registry.execute('INSERT OR IGNORE INTO party_projects (party_id,project_id,created_at) VALUES (?,?,?)', (party_id, project_id, datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
                    registry.commit()
                    session['active_project_name'] = subject
                finally:
                    registry.close()
                utils.log_action(session['user']['username'], action, subject)
                flash(message, 'success')
            except (ValueError, sqlite3.IntegrityError) as error:
                conn.rollback()
                flash(str(error) if isinstance(error, ValueError) else 'شمارهٔ قرارداد تکراری است.', 'error')
            finally:
                conn.close()
            return redirect(url_for('project_contracts', project_id=project_id))

        if not auth.has_permission('contracts.view'):
            conn.close()
            return 'Access Denied', 403
        contract_id = request.args.get('edit', type=int)
        contracts = [dict(row) for row in conn.execute('SELECT * FROM project_contracts ORDER BY id DESC').fetchall()]
        conn.close()
        parties = [party for party in _party_visibility_context() if party['is_active']]
        employer_parties = [party for party in parties if party.get('is_employer') or party.get('party_type') == 'employer']
        manager_parties = [party for party in parties if party.get('party_type') == 'manager_project']
        editing = next((item for item in contracts if item['id'] == contract_id), None)
        for item in contracts:
            item['start_date_jalali'] = _iso_to_jalali(item['start_date'])
            item['end_date_jalali'] = _iso_to_jalali(item['end_date'])
        if editing:
            editing['start_date_jalali'] = _iso_to_jalali(editing['start_date'])
            editing['end_date_jalali'] = _iso_to_jalali(editing['end_date'])
        project_choices = [item for item in utils.list_projects() if not item['deletion_token']]
        if session['user']['username'] != 'admin':
            project_choices = [item for item in project_choices if item['id'] in assigned]
        registry = utils.get_auth_db_connection()
        try:
            current_project = dict(registry.execute('SELECT * FROM projects WHERE id=?',(project_id,)).fetchone())
        finally:
            registry.close()
        current_project['start_date_jalali'] = _iso_to_jalali(current_project.get('start_date'))
        session['active_project_id'] = project_id
        session['active_project_name'] = current_project['name']
        return render_template('project_contracts.html', contracts=contracts, editing=editing, parties=parties,
                               employer_parties=employer_parties,
                               manager_parties=manager_parties,
                               contract_types=CONTRACT_TYPES, contract_statuses=CONTRACT_STATUSES,
                               project_choices=project_choices, current_project=current_project, project_id=project_id)

    @app.route('/secondary_contracts', methods=['GET', 'POST'])
    @auth.login_required
    def secondary_contracts():
        project_id = request.values.get('project_id', type=int) or session.get('active_project_id')
        assigned = utils.get_user_project_ids(session['user']['username'])
        if session['user']['username'] != 'admin' and project_id not in assigned:
            return 'Access Denied', 403
        if not project_id:
            return redirect(url_for('select_project'))
        if request.method == 'POST' and request.form.get('action') == 'create_project':
            if not auth.has_permission('projects.create') or not auth.has_permission('contracts.create'):
                return 'Access Denied', 403
            try:
                name = request.form.get('name','').strip()
                employer = request.form.get('employer_name','').strip() or None
                start = _jalali_to_iso(request.form.get('start_date'))
                duration = request.form.get('contract_duration_months', type=int)
                estimate = _number(request.form.get('estimate_amount'))
                manager_pct = _number(request.form.get('manager_percentage'))
                if duration is not None and duration < 0 or estimate is not None and estimate < 0 or manager_pct is None or not 0 <= manager_pct <= 100:
                    raise ValueError('مدت، برآورد یا درصد مدیر معتبر نیست.')
                new_id = utils.create_project(name, employer, start, duration, estimate, manager_pct)
                if session['user']['username'] != 'admin':
                    master = utils.get_auth_db_connection()
                    try:
                        master.execute('INSERT OR IGNORE INTO user_projects(username,project_id) VALUES (?,?)', (session['user']['username'],new_id)); master.commit()
                    finally: master.close()
                session['active_project_id'] = new_id; session['active_project_name'] = name
                flash('پروژه ساخته شد؛ اکنون قرارداد اصلی آن را تکمیل کنید.', 'success')
                return redirect(url_for('project_contracts'))
            except (ValueError, sqlite3.IntegrityError) as error:
                flash(str(error) if isinstance(error, ValueError) else 'نام پروژه تکراری است.', 'error')
                return redirect(url_for('project_contracts'))
        conn = utils.get_db_connection(project_id)
        if request.method == 'POST':
            contract_id = request.form.get('contract_id', type=int)
            permission = 'secondary_contracts.edit' if contract_id else 'secondary_contracts.create'
            if not auth.has_permission(permission):
                conn.close()
                return 'Access Denied', 403
            try:
                category = request.form.get('category', 'subcontract')
                contract_type = request.form.get('contract_type', 'lump_sum')
                status = request.form.get('status', 'draft')
                if category not in {'design', 'subcontract', 'supply', 'other'}:
                    raise ValueError('نوع همکاری معتبر نیست.')
                if contract_type not in {item[0] for item in CONTRACT_TYPES}:
                    raise ValueError('نوع قرارداد معتبر نیست.')
                if status not in {'draft', 'active', 'suspended', 'completed', 'cancelled'}:
                    raise ValueError('وضعیت قرارداد معتبر نیست.')
                subject = request.form.get('subject', '').strip()
                if not subject:
                    raise ValueError('عنوان قرارداد یا شرح خدمت را وارد کنید.')
                party_id = request.form.get('party_id', type=int)
                party_name = ''
                if not party_id or party_id not in {party['id'] for party in _party_visibility_context()}:
                    raise ValueError('متعامل را از فهرست اشخاص حقیقی یا حقوقی انتخاب کنید.')
                master = utils.get_auth_db_connection()
                try:
                    party = master.execute(
                        "SELECT name,party_type FROM parties WHERE id=? AND is_active=1 AND party_type IN ('person','company')",
                        (party_id,)
                    ).fetchone()
                finally:
                    master.close()
                if not party:
                    raise ValueError('فقط متعامل حقیقی یا حقوقی فعال قابل انتخاب است.')
                party_name = party['name']
                amount_text = request.form.get('amount', '').strip().replace(',', '')
                amount = _number(amount_text)
                duration_text = request.form.get('contract_duration_days', '').strip().translate(
                    str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')
                )
                try:
                    duration_days = int(duration_text) if duration_text else None
                except ValueError:
                    raise ValueError('مدت قرارداد باید به روز و عدد صحیح باشد.')
                if duration_days is None or duration_days <= 0:
                    raise ValueError('مدت قرارداد باید تعداد روزی صحیح و بیشتر از صفر باشد.')
                manager_pct = None
                retention_text = request.form.get('retention_percent', '').strip()
                retention = _number(retention_text) or 0
                if not 0 <= retention <= 100:
                    raise ValueError('درصد کسورات باید بین صفر تا ۱۰۰ باشد.')
                start_iso = _jalali_to_iso(request.form.get('start_date'))
                if not start_iso:
                    raise ValueError('برای محاسبهٔ پایان قرارداد، تاریخ شروع را وارد کنید.')
                start_date = _parse_jalali_date(request.form.get('start_date'))
                end_iso = (start_date.togregorian() + timedelta(days=duration_days)).isoformat()
                if start_iso and end_iso and end_iso < start_iso:
                    raise ValueError('تاریخ پایان باید پس از تاریخ شروع باشد.')
                selected_codes = sorted(set(code.strip() for code in request.form.getlist('wbs_codes') if code.strip()))
                selected_estimate_ids = sorted(set(request.form.getlist('estimate_item_ids', type=int)))
                estimate_quantity_by_id = {}
                estimate_items_by_id = {}
                if selected_estimate_ids:
                    if category != 'supply':
                        raise ValueError('انتخاب اقلام متره فقط برای قرارداد تأمین مصالح و کالا مجاز است.')
                    marks = ','.join('?' for _ in selected_estimate_ids)
                    estimate_items_by_id = {row['id']: dict(row) for row in conn.execute(
                        f'''SELECT ei.id,ei.item_code,ei.description,ei.unit,
                                   ei.quantity,ei.unit_price,ei.quantity AS estimated_quantity,
                                   ev.status AS version_status
                            FROM estimate_items ei JOIN estimate_versions ev ON ev.id=ei.version_id
                            WHERE ei.id IN ({marks}) ''',
                        selected_estimate_ids
                    ).fetchall()}
                    if set(estimate_items_by_id) != set(selected_estimate_ids):
                        raise ValueError('یکی از اقلام انتخابی در مترهٔ مصالح پروژه معتبر نیست.')
                    existing_estimate_links = set()
                    if contract_id:
                        existing_estimate_links = {row['estimate_item_id'] for row in conn.execute(
                            'SELECT estimate_item_id FROM secondary_contract_estimate_items WHERE contract_id=?',
                            (contract_id,)
                        ).fetchall()}
                    for estimate_item_id in selected_estimate_ids:
                        if estimate_items_by_id[estimate_item_id]['version_status'] != 'active' and estimate_item_id not in existing_estimate_links:
                            raise ValueError('فقط اقلام نسخهٔ فعال متره قابل افزودن هستند؛ اقلام نسخهٔ پیشین فقط برای حفظ قرارداد قبلی نمایش داده می‌شوند.')
                        raw_quantity = request.form.get(f'estimate_quantity_{estimate_item_id}', '').strip()
                        required_quantity = _number(raw_quantity)
                        if required_quantity is None or not math.isfinite(required_quantity) or required_quantity <= 0:
                            raise ValueError(f'مقدار موردنیاز قلم متره {estimate_items_by_id[estimate_item_id]["description"]} باید بیشتر از صفر باشد.')
                        estimate_quantity_by_id[estimate_item_id] = required_quantity
                allocation_by_code = {}
                line_data_by_code = {}
                if category == 'supply' and selected_codes:
                    raise ValueError('برای قرارداد تأمین مصالح و کالا، اقلام را از جدول متره انتخاب کنید؛ WBS جداگانه قابل انتخاب نیست.')
                if contract_type == 'cost_plus' and selected_codes:
                    raise ValueError('برای سایر قراردادها انتخاب WBS مجاز نیست.')
                actual_wbs_codes = list(selected_codes)
                if actual_wbs_codes:
                    marks = ','.join('?' for _ in actual_wbs_codes)
                    found_codes = {row['wbs_code'] for row in conn.execute(
                        f'SELECT wbs_code FROM project_wbs WHERE wbs_code IN ({marks})', actual_wbs_codes
                    ).fetchall()}
                    if found_codes != set(actual_wbs_codes):
                        raise ValueError('یکی از فعالیت‌های انتخاب‌شده در WBS این پروژه وجود ندارد.')
                for code in selected_codes:
                    raw_share = request.form.get(f'wbs_share_{code}', '').strip()
                    share = _number(raw_share) if raw_share else None
                    if contract_type == 'lump_sum' and share is None:
                        raise ValueError(f'درصد سهم آیتم {code} را برای قرارداد سرجمع وارد کنید.')
                    if share is not None and (not math.isfinite(share) or not 0 <= share <= 100):
                        raise ValueError('سهم هر فعالیت باید بین صفر تا صد درصد باشد.')
                    allocation_by_code[code] = share
                    quantity = unit_price = line_amount = None
                    if contract_type == 'unit_price':
                        quantity = _number(request.form.get(f'contract_quantity_{code}', ''))
                        unit_price = _number(request.form.get(f'unit_price_{code}', ''))
                        if quantity is None or not math.isfinite(quantity) or quantity <= 0:
                            raise ValueError(f'مقدار قراردادی آیتم {code} باید بیشتر از صفر باشد.')
                        if unit_price is None or not math.isfinite(unit_price) or unit_price <= 0:
                            raise ValueError(f'قیمت واحد آیتم {code} معتبر نیست.')
                        line_amount = quantity * unit_price
                        if not math.isfinite(line_amount):
                            raise ValueError(f'مبلغ ردیف آیتم {code} بیش از محدودهٔ مجاز است.')
                    line_data_by_code[code] = (quantity, unit_price, line_amount)

                if contract_type == 'cost_plus':
                    if amount is None or not math.isfinite(amount) or amount < 0:
                        raise ValueError('مبلغ کل سایر قراردادها را وارد کنید.')
                elif contract_type == 'unit_price':
                    if category == 'supply':
                        if not selected_estimate_ids:
                            raise ValueError('برای قرارداد واحدبهایی تأمین مصالح، دست‌کم یک قلم متره با مقدار موردنیاز انتخاب کنید.')
                        if any(float(estimate_items_by_id[item_id]['unit_price'] or 0) <= 0 for item_id in selected_estimate_ids):
                            raise ValueError('قیمت واحد اقلام انتخابی در نسخهٔ فعال متره باید بیشتر از صفر باشد.')
                        amount = sum(estimate_quantity_by_id[item_id] * float(estimate_items_by_id[item_id]['unit_price'] or 0) for item_id in selected_estimate_ids)
                    else:
                        if not selected_codes:
                            raise ValueError('برای قرارداد فهرست‌بهایی دست‌کم یک آیتم WBS انتخاب کنید.')
                        amount = sum(data[2] or 0 for data in line_data_by_code.values())
                    if not math.isfinite(amount):
                        raise ValueError('جمع مبلغ ردیف‌های قرارداد بیش از محدودهٔ مجاز است.')
                elif amount is None or not math.isfinite(amount) or amount < 0:
                    raise ValueError('مبلغ کل قرارداد سرجمع را وارد کنید.')
                values = (
                    request.form.get('contract_no', '').strip() or None,
                    category, contract_type, party_id, party_name, subject,
                    request.form.get('scope', '').strip() or DEFAULT_SECONDARY_SCOPE, amount, None, duration_days, None, start_iso, end_iso,
                    request.form.get('payment_terms', '').strip() or DEFAULT_SECONDARY_PAYMENT_TERMS, retention, status,
                    request.form.get('notes', '').strip() or DEFAULT_SECONDARY_NOTES, datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                )
                if not contract_id:
                    contract_no = request.form.get('contract_no', '').strip()
                    if contract_no and conn.execute(
                        'SELECT 1 FROM secondary_contracts WHERE contract_no=?', (contract_no,)
                    ).fetchone():
                        raise ValueError('شمارهٔ قرارداد تکراری است.')
                conn.execute('BEGIN IMMEDIATE')
                if contract_id:
                    changed = conn.execute('''UPDATE secondary_contracts SET contract_no=?, category=?, contract_type=?, party_id=?, party_name=?, subject=?, scope=?, amount=?, contract_duration_months=?, contract_duration_days=?, manager_percentage=?, start_date=?, end_date=?, payment_terms=?, retention_percent=?, status=?, notes=?, updated_at=?, party_approved_at=NULL, party_approved_by=NULL WHERE id=?''', (*values, contract_id)).rowcount
                    if not changed:
                        raise ValueError('قرارداد فرعی برای ویرایش پیدا نشد.')
                    conn.execute('DELETE FROM secondary_contract_wbs WHERE contract_id=?', (contract_id,))
                    conn.execute('DELETE FROM secondary_contract_estimate_items WHERE contract_id=?', (contract_id,))
                    saved_id = contract_id
                    action = 'ویرایش قرارداد فرعی'
                    message = 'قرارداد فرعی ویرایش شد.'
                else:
                    viewer_code = str(secrets.randbelow(9000) + 1000)
                    while conn.execute('SELECT 1 FROM secondary_contracts WHERE viewer_code=?', (viewer_code,)).fetchone():
                         viewer_code = str(secrets.randbelow(9000) + 1000)
                    cursor = conn.execute('''INSERT INTO secondary_contracts (contract_no, category, contract_type, party_id, party_name, subject, scope, amount, contract_duration_months, contract_duration_days, manager_percentage, start_date, end_date, payment_terms, retention_percent, status, notes, viewer_code, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', (*values[:-1], values[-1], viewer_code, values[-1], values[-1]))
                    saved_id = cursor.lastrowid
                    action = 'ثبت قرارداد فرعی'
                    message = 'قرارداد فرعی ثبت شد.'
                conn.executemany(
                    '''INSERT INTO secondary_contract_wbs
                       (contract_id, wbs_code, allocation_percent, contract_quantity, unit_price, line_amount)
                       VALUES (?, ?, ?, ?, ?, ?)''',
                    [(saved_id, code, allocation_by_code.get(code), *line_data_by_code[code]) for code in selected_codes]
                )
                conn.executemany(
                    '''INSERT INTO secondary_contract_estimate_items
                       (contract_id, estimate_item_id, required_quantity) VALUES (?, ?, ?)''',
                    [(saved_id, item_id, estimate_quantity_by_id[item_id]) for item_id in selected_estimate_ids]
                )
                conn.execute('''
                    UPDATE secondary_contracts
                    SET remaining_contract_amount = COALESCE(amount, 0) - COALESCE((
                        SELECT SUM(pc.total_amount) FROM petty_cash pc
                        WHERE pc.secondary_contract_id = secondary_contracts.id
                          AND COALESCE(pc.description, '') != '$$دستمزد مدیر'
                    ), 0)
                    WHERE id = ?
                ''', (saved_id,))
                if not contract_id:
                    message += ' کد مشاهدهٔ اختصاصی همین قرارداد ساخته شد.'
                conn.commit()
                utils.log_action(session['user']['username'], action, f'{party_name} — {subject}')
                flash(message, 'success')
            except (ValueError, sqlite3.IntegrityError) as error:
                conn.rollback()
                flash(str(error) if isinstance(error, ValueError) else 'شمارهٔ قرارداد تکراری است.', 'error')
            finally:
                conn.close()
            return redirect(url_for('secondary_contracts'))

        if not auth.has_permission('secondary_contracts.view'):
            conn.close()
            return 'Access Denied', 403
        master = utils.get_auth_db_connection()
        try:
            viewer_scope = master.execute(
                'SELECT party_id FROM secondary_contract_viewers WHERE username=? AND project_id=?',
                (session['user']['username'], project_id)
            ).fetchone()
        finally:
            master.close()
        if viewer_scope:
            contracts = [dict(row) for row in conn.execute(
                'SELECT * FROM secondary_contracts WHERE party_id=? ORDER BY id DESC',
                (viewer_scope['party_id'],)
            ).fetchall()]
        else:
            contracts = [dict(row) for row in conn.execute('SELECT * FROM secondary_contracts ORDER BY id DESC').fetchall()]
        editing_id_for_totals = request.args.get('edit', type=int)
        linked_rows = conn.execute('SELECT contract_id, wbs_code, allocation_percent, contract_quantity, unit_price, line_amount FROM secondary_contract_wbs ORDER BY wbs_code').fetchall()
        wbs_rows = [dict(row) for row in conn.execute('SELECT wbs_code, activity, unit, total_quantity, manual_progress_percent FROM project_wbs ORDER BY sort_order, id').fetchall()]
        estimate_material_rows = [dict(row) for row in conn.execute('''
            SELECT ei.id,ei.version_id,ei.item_code,ei.description,ei.unit,ei.quantity,
                   ei.unit_price,ei.quantity AS estimated_quantity,
                   ev.version_no,ev.title,ev.status AS version_status
            FROM estimate_items ei JOIN estimate_versions ev ON ev.id=ei.version_id
            WHERE ev.status='active'
            ORDER BY ei.item_code,ei.id
        ''').fetchall()]
        contract_estimate_rows = [dict(row) for row in conn.execute('''
            SELECT l.contract_id,l.estimate_item_id,l.required_quantity,
                   ei.item_code,ei.description,ei.unit,ei.quantity,ei.unit_price,
                   ev.version_no,ev.title,ev.status AS version_status
            FROM secondary_contract_estimate_items l
            JOIN estimate_items ei ON ei.id=l.estimate_item_id
            JOIN estimate_versions ev ON ev.id=ei.version_id
            ORDER BY l.id
        ''').fetchall()]
        available_estimate_ids = {row['id'] for row in estimate_material_rows}
        for row in contract_estimate_rows:
            if row['contract_id'] == editing_id_for_totals and row['estimate_item_id'] not in available_estimate_ids:
                estimate_material_rows.append({
                    **row,
                    'id': row['estimate_item_id'],
                    'estimated_quantity': row['quantity'],
                })
        expenses_by_wbs = {row['wbs_code']: row for row in conn.execute('''
            SELECT pw.wbs_code, SUM(pw.wbs_coverage_percent) AS coverage, COUNT(*) AS rows_count
            FROM petty_cash_wbs pw JOIN petty_cash pc ON pc.id=pw.petty_cash_id
            GROUP BY pw.wbs_code
        ''').fetchall()}
        contract_coverage_by_wbs = {}
        if editing_id_for_totals:
            contract_coverage_by_wbs = {row['wbs_code']: float(row['coverage'] or 0) for row in conn.execute('''
                SELECT pw.wbs_code, SUM(pw.wbs_coverage_percent) AS coverage
                FROM petty_cash_wbs pw JOIN petty_cash pc ON pc.id=pw.petty_cash_id
                WHERE pc.secondary_contract_id=?
                  AND COALESCE(pc.exclude_manager_calculation, 0)=0
                  AND COALESCE(pc.description, '') != '$$دستمزد مدیر'
                GROUP BY pw.wbs_code
            ''', (editing_id_for_totals,)).fetchall()}
        executions_by_wbs = {row['wbs_code']: row['quantity'] or 0 for row in conn.execute('''
            SELECT wbs_code, SUM(quantity) AS quantity FROM execution_records
            WHERE status='approved' AND wbs_code IS NOT NULL GROUP BY wbs_code
        ''').fetchall()}
        completed_plans = {row['wbs_code'] for row in conn.execute(
            "SELECT wbs_code FROM activity_plans WHERE status='completed' AND wbs_code IS NOT NULL"
        ).fetchall()}
        contracted_by_wbs = {row['wbs_code']: row['share'] for row in conn.execute('''
            SELECT l.wbs_code, SUM(l.allocation_percent) AS share
            FROM secondary_contract_wbs l JOIN secondary_contracts c ON c.id=l.contract_id
            WHERE c.status IN ('active','suspended','completed')
              AND l.allocation_percent IS NOT NULL
              AND (? IS NULL OR l.contract_id != ?)
            GROUP BY l.wbs_code
        ''', (editing_id_for_totals, editing_id_for_totals)).fetchall()}
        conn.close()
        links_by_contract = {}
        shares_by_contract = {}
        line_data_by_contract = {}
        estimate_data_by_contract = {}
        estimate_quantities_by_contract = {}
        for link in linked_rows:
            links_by_contract.setdefault(link['contract_id'], []).append(link['wbs_code'])
            shares_by_contract.setdefault(link['contract_id'], {})[link['wbs_code']] = link['allocation_percent']
            line_data_by_contract.setdefault(link['contract_id'], {})[link['wbs_code']] = {
                'contract_quantity': link['contract_quantity'],
                'unit_price': link['unit_price'],
                'line_amount': link['line_amount'],
            }
        for link in contract_estimate_rows:
            estimate_data_by_contract.setdefault(link['contract_id'], []).append(link)
            estimate_quantities_by_contract.setdefault(link['contract_id'], {})[link['estimate_item_id']] = link['required_quantity']
        for item in contracts:
            item['start_date_jalali'] = _iso_to_jalali(item['start_date'])
            item['end_date_jalali'] = _iso_to_jalali(item['end_date'])
            if item.get('contract_duration_days') is None and item.get('start_date') and item.get('end_date'):
                try:
                    start_day = datetime.strptime(item['start_date'][:10], '%Y-%m-%d').date()
                    end_day = datetime.strptime(item['end_date'][:10], '%Y-%m-%d').date()
                    item['contract_duration_days'] = max(1, (end_day - start_day).days)
                except ValueError:
                    pass
            item['wbs_codes'] = links_by_contract.get(item['id'], [])
            item['wbs_share_by_code'] = shares_by_contract.get(item['id'], {})
            item['wbs_line_data'] = line_data_by_contract.get(item['id'], {})
            item['estimate_items'] = estimate_data_by_contract.get(item['id'], [])
            item['estimate_item_quantities'] = estimate_quantities_by_contract.get(item['id'], {})
        for row in wbs_rows:
            code = row['wbs_code']
            expense_info = expenses_by_wbs.get(code)
            if expense_info and expense_info['rows_count']:
                progress_pct = min(100.0, max(0.0, float(expense_info['coverage'] or 0)))
            elif row.get('manual_progress_percent') is not None:
                progress_pct = min(100.0, max(0.0, float(row['manual_progress_percent'] or 0)))
            elif code in completed_plans:
                progress_pct = 100.0
            else:
                planned = float(row.get('total_quantity') or 0)
                executed = float(executions_by_wbs.get(code, 0) or 0)
                progress_pct = min(100.0, executed * 100 / planned) if planned > 0 else 0.0
            row['current_progress_percent'] = progress_pct
            row['currently_contracted_percent'] = float(contracted_by_wbs.get(code, 0) or 0)
            row['editing_contract_coverage_percent'] = float(contract_coverage_by_wbs.get(code, 0) or 0)
        contract_id = request.args.get('edit', type=int)
        editing = next((item for item in contracts if item['id'] == contract_id), None)
        if editing:
            editing['remaining_contract_amount'] = float(editing.get('remaining_contract_amount') or 0)
            for row in wbs_rows:
                code = row['wbs_code']
                link_data = editing.get('wbs_line_data', {}).get(code, {})
                allocation = editing.get('wbs_share_by_code', {}).get(code)
                coverage = row.get('editing_contract_coverage_percent', 0)
                if editing['contract_type'] == 'unit_price':
                    contracted_quantity = float(link_data.get('contract_quantity') or 0)
                    project_quantity = float(row.get('total_quantity') or 0)
                    completed_quantity = min(contracted_quantity, project_quantity * coverage / 100)
                    row['contract_remaining_quantity'] = max(0, contracted_quantity - completed_quantity)
                    row['contract_completion_label'] = 'تکمیل‌شده' if row['contract_remaining_quantity'] <= 0.000001 else 'باقی‌مانده'
                elif allocation is not None:
                    row['contract_remaining_percent'] = max(0, float(allocation) - min(float(allocation), coverage))
                    row['contract_completion_label'] = 'تکمیل‌شده' if row['contract_remaining_percent'] <= 0.000001 else 'باقی‌مانده'
        master = utils.get_auth_db_connection()
        try:
            party_rows = [dict(row) for row in master.execute("SELECT id, name, specialties, party_type FROM parties WHERE is_active=1 AND party_type IN ('person','company') ORDER BY name COLLATE NOCASE").fetchall()]
        finally:
            master.close()
        visible_ids = {party['id'] for party in _party_visibility_context()}
        parties = [party for party in party_rows if party['id'] in visible_ids]
        party_type_labels = {party['id']: ('شخص حقیقی' if party['party_type'] == 'person' else 'شخص حقوقی') for party in party_rows}
        for item in contracts:
            item['party_type_label'] = party_type_labels.get(item.get('party_id'), '—')
        return render_template('secondary_contracts.html', contracts=contracts, editing=editing,
            parties=parties, wbs_rows=wbs_rows, estimate_material_rows=estimate_material_rows,
            contract_types=SECONDARY_CONTRACT_TYPES,
            default_scope=DEFAULT_SECONDARY_SCOPE,
            default_payment_terms=DEFAULT_SECONDARY_PAYMENT_TERMS,
            default_notes=DEFAULT_SECONDARY_NOTES,
            categories=[('design', 'طراحی و مشاوره'), ('subcontract', 'پیمانکاری اجرایی'), ('supply', 'تأمین کالا و مصالح'), ('other', 'سایر')],
            statuses=[('draft', 'پیش‌نویس'), ('active', 'فعال'), ('suspended', 'متوقف'), ('completed', 'خاتمه‌یافته'), ('cancelled', 'لغوشده')])

    @app.route('/secondary_contracts/<int:contract_id>/print', methods=['GET', 'POST'])
    def print_secondary_contract(contract_id):
        project_id = request.args.get('project_id', type=int) or session.get('active_project_id')
        if not project_id:
            return 'نشانی قرارداد ناقص است.', 400
        logged_user = session.get('user')
        if logged_user:
            assigned = utils.get_user_project_ids(logged_user['username'])
            if not auth.has_permission('secondary_contracts.view') or (logged_user['username'] != 'admin' and project_id not in assigned):
                return 'Access Denied', 403
        access_key = f'secondary_contract_access:{project_id}:{contract_id}'
        conn = utils.get_db_connection(project_id)
        try:
            row = conn.execute('SELECT * FROM secondary_contracts WHERE id=?', (contract_id,)).fetchone()
            if not row:
                return 'قرارداد پیدا نشد.', 404
            contract = dict(row)
            has_access = bool(session.get(access_key))
            if not has_access and request.method == 'POST' and request.form.get('action') == 'verify_code':
                submitted_code = request.form.get('verification_code', '').strip()
                saved_code = contract.get('viewer_code') or ''
                if saved_code and secrets.compare_digest(submitted_code, saved_code):
                    session[access_key] = True
                    return redirect(url_for('print_secondary_contract', contract_id=contract_id, project_id=project_id))
                return render_template('secondary_contract_access.html', contract_id=contract_id, project_id=project_id, error='کد واردشده نادرست است.'), 401
            if not has_access:
                return render_template('secondary_contract_access.html', contract_id=contract_id, project_id=project_id), 200
            if request.method == 'POST' and request.form.get('action') == 'approve' and not contract.get('party_approved_at'):
                approved_at = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                approved_by = logged_user.get('username') if logged_user else 'verification_code'
                conn.execute('UPDATE secondary_contracts SET party_approved_at=?,party_approved_by=? WHERE id=? AND party_approved_at IS NULL', (approved_at, approved_by, contract_id))
                conn.commit()
                contract = dict(conn.execute(
                    'SELECT * FROM secondary_contracts WHERE id=?', (contract_id,)
                ).fetchone())
            contract['start_date_jalali'] = _iso_to_jalali(contract.get('start_date'))
            contract['end_date_jalali'] = _iso_to_jalali(contract.get('end_date'))
            contract['start_date_words'] = _jalali_date_to_words(contract['start_date_jalali'])
            contract['end_date_words'] = _jalali_date_to_words(contract['end_date_jalali'])
            contract['amount_words'] = _number_to_persian_words(contract.get('amount')) if contract.get('amount') is not None else ''
            contract['scope'] = contract.get('scope') or DEFAULT_SECONDARY_SCOPE
            contract['payment_terms'] = contract.get('payment_terms') or DEFAULT_SECONDARY_PAYMENT_TERMS
            contract['notes'] = contract.get('notes') or DEFAULT_SECONDARY_NOTES
            if contract.get('contract_duration_days') is None and contract.get('start_date') and contract.get('end_date'):
                start_day = datetime.strptime(contract['start_date'][:10], '%Y-%m-%d').date()
                end_day = datetime.strptime(contract['end_date'][:10], '%Y-%m-%d').date()
                contract['contract_duration_days'] = max(1, (end_day - start_day).days)
            contract['wbs_lines'] = [dict(line) for line in conn.execute('''
                SELECT l.wbs_code,l.allocation_percent,l.contract_quantity,l.unit_price,l.line_amount,
                       w.activity,w.unit
                FROM secondary_contract_wbs l LEFT JOIN project_wbs w ON w.wbs_code=l.wbs_code
                WHERE l.contract_id=? ORDER BY w.sort_order,w.id,l.id
            ''', (contract_id,)).fetchall()]
            contract['estimate_lines'] = [dict(line) for line in conn.execute('''
                SELECT ei.item_code,ei.description,ei.unit,ei.quantity,ei.unit_price,
                       l.required_quantity,
                       l.required_quantity*ei.unit_price AS line_amount
                FROM secondary_contract_estimate_items l
                JOIN estimate_items ei ON ei.id=l.estimate_item_id
                WHERE l.contract_id=? ORDER BY ei.item_code,ei.id
            ''', (contract_id,)).fetchall()]
        finally:
            conn.close()
        party_type = None
        if contract.get('party_id'):
            master = utils.get_auth_db_connection()
            try:
                party = master.execute('SELECT party_type FROM parties WHERE id=?', (contract['party_id'],)).fetchone()
                party_type = party['party_type'] if party else None
            finally:
                master.close()
        project = next((item for item in utils.list_projects() if item['id'] == project_id), {})
        return render_template(
            'secondary_contract_print.html', contract=contract, project=project,
            contract_pdf_url=request.url_root.rstrip('/') + url_for('print_secondary_contract', contract_id=contract_id, project_id=project_id),
            party_viewer=bool(session.get(access_key)),
            party_type_label={'person': 'شخص حقیقی', 'company': 'شخص حقوقی'}.get(party_type, '—'),
            contract_type_label=dict(SECONDARY_CONTRACT_TYPES).get(contract['contract_type'], contract['contract_type']),
            category_label=dict([('design', 'طراحی و مشاوره'), ('subcontract', 'پیمانکاری اجرایی'), ('supply', 'تأمین کالا و مصالح'), ('other', 'سایر')]).get(contract['category'], contract['category']),
            status_label=dict([('draft', 'پیش‌نویس'), ('active', 'فعال'), ('suspended', 'متوقف'), ('completed', 'خاتمه‌یافته'), ('cancelled', 'لغوشده')]).get(contract['status'], contract['status'])
        )

