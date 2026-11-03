from datetime import datetime
import math
import jdatetime
import sqlite3
import os
from flask import flash, redirect, render_template, request, session, url_for
import auth
import utils


PARTY_TYPES = [
    ('company', 'شخص حقوقی / شرکت'), ('person', 'شخص حقیقی'), ('employer', 'کارفرما'), ('other', 'سایر')
]
CONTRACT_TYPES = [
    ('lump_sum', 'سرجمع'), ('unit_price', 'فهرست‌بهایی'),
    ('cost_plus', 'مدیریت پیمان'), ('unspecified', 'تعیین‌نشده؛ پروژهٔ منتقل‌شده')
]
CONTRACT_STATUSES = [
    ('draft', 'پیش‌نویس'), ('active', 'فعال'), ('suspended', 'متوقف'),
    ('completed', 'خاتمه‌یافته')
]


def _number(value):
    value = (value or '').strip().translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789'))
    value = value.replace(',', '').replace('٬', '').replace('٫', '.')
    return float(value) if value else None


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
                                    ('estimate_items', 'supplier_party_id'),
                                    ('execution_records', 'party_id'),
                                    ('project_costs', 'party_id'),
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
                if not selected_project_ids:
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
            return redirect(url_for('parties_directory'))

        parties = _party_visibility_context()
        projects = [dict(project) for project in utils.list_projects()]
        if session['user']['username'] != 'admin':
            allowed_ids = set(utils.get_user_project_ids(session['user']['username']))
            projects = [project for project in projects if project['id'] in allowed_ids and not project.get('deletion_token')]
        else:
            projects = [project for project in projects if not project.get('deletion_token')]
        return render_template('parties.html', parties=parties, party_types=PARTY_TYPES, project_choices=projects)

    @app.route('/project_contracts', methods=['GET', 'POST'])
    @auth.login_required
    def project_contracts():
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
                employer = None
                if party_id and party_id not in {party['id'] for party in _party_visibility_context()}:
                    raise ValueError('کارفرمای انتخاب‌شده در فهرست مجاز شما نیست.')
                if party_id:
                    master = utils.get_auth_db_connection()
                    try:
                        employer = master.execute('SELECT id,name FROM parties WHERE id=? AND is_active=1', (party_id,)).fetchone()
                    finally:
                        master.close()
                    if not employer:
                        raise ValueError('کارفرمای انتخاب‌شده پیدا نشد یا غیرفعال است.')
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
                contract_no = request.form.get('contract_no', '').strip() or None
                subject = request.form.get('subject', '').strip()
                if not subject:
                    raise ValueError('موضوع قرارداد را وارد کنید.')
                start_iso = _jalali_to_iso(request.form.get('start_date'))
                end_iso = _jalali_to_iso(request.form.get('end_date'))
                if start_iso and end_iso and end_iso < start_iso:
                    raise ValueError('تاریخ پایان قرارداد باید پس از تاریخ شروع باشد.')
                values = (
                    contract_no, contract_type, party_id, employer['name'] if employer else request.form.get('employer_name', '').strip(),
                    subject, amount, estimate, duration, manager_pct, start_iso, end_iso,
                    request.form.get('payment_terms', '').strip(), retention, status,
                    request.form.get('notes', '').strip(), datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                )
                if contract_id:
                    changed = conn.execute('''UPDATE project_contracts SET contract_no=?, contract_type=?, employer_party_id=?, employer_name=?, subject=?, amount=?, estimate_amount=?, contract_duration_months=?, manager_percentage=?, start_date=?, end_date=?, payment_terms=?, retention_percent=?, status=?, notes=?, updated_at=? WHERE id=?''', (*values, contract_id)).rowcount
                    if not changed:
                        raise ValueError('قرارداد برای ویرایش پیدا نشد.')
                    message = 'قرارداد ویرایش شد.'
                    action = 'ویرایش قرارداد اصلی'
                else:
                    if conn.execute('SELECT 1 FROM project_contracts LIMIT 1').fetchone():
                        raise ValueError('برای این پروژه قرارداد اصلی ثبت شده است؛ همان قرارداد را ویرایش کنید.')
                    conn.execute('''INSERT INTO project_contracts (contract_no, contract_type, employer_party_id, employer_name, subject, amount, estimate_amount, contract_duration_months, manager_percentage, start_date, end_date, payment_terms, retention_percent, status, notes, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', (*values[:-1], values[-1], values[-1]))
                    message = 'قرارداد اصلی ثبت شد.'
                    action = 'ثبت قرارداد اصلی'
                conn.commit()
                registry = utils.get_auth_db_connection()
                try:
                    registry.execute('UPDATE projects SET name=?, employer_name=?, start_date=?, contract_duration_months=?, estimate_amount=?, manager_percentage=? WHERE id=?',
                        (subject, values[3] or None, start_iso, duration, estimate, manager_pct, project_id))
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
        editing = next((item for item in contracts if item['id'] == contract_id), None)
        for item in contracts:
            item['start_date_jalali'] = _iso_to_jalali(item['start_date'])
            item['end_date_jalali'] = _iso_to_jalali(item['end_date'])
        if editing:
            editing['start_date_jalali'] = _iso_to_jalali(editing['start_date'])
            editing['end_date_jalali'] = _iso_to_jalali(editing['end_date'])
        project_choices = utils.list_projects()
        if session['user']['username'] != 'admin':
            project_choices = [item for item in project_choices if item['id'] in assigned]
        registry = utils.get_auth_db_connection()
        try:
            current_project = dict(registry.execute('SELECT * FROM projects WHERE id=?',(project_id,)).fetchone())
        finally:
            registry.close()
        session['active_project_id'] = project_id
        session['active_project_name'] = current_project['name']
        return render_template('project_contracts.html', contracts=contracts, editing=editing, parties=parties,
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
                party_name = request.form.get('party_name', '').strip()
                if party_id and party_id not in {party['id'] for party in _party_visibility_context()}:
                    raise ValueError('متعامل انتخاب‌شده در فهرست مجاز شما نیست.')
                if party_id:
                    master = utils.get_auth_db_connection()
                    try:
                        party = master.execute('SELECT name FROM parties WHERE id=? AND is_active=1', (party_id,)).fetchone()
                    finally:
                        master.close()
                    if not party:
                        raise ValueError('متعامل انتخاب‌شده پیدا نشد یا غیرفعال است.')
                    party_name = party['name']
                elif not party_name:
                    raise ValueError('متعامل را انتخاب کنید یا نام او را وارد کنید.')
                amount_text = request.form.get('amount', '').strip().replace(',', '')
                amount = _number(amount_text)
                estimate = _number(request.form.get('estimate_amount'))
                duration = request.form.get('contract_duration_months', type=int)
                manager_pct = _number(request.form.get('manager_percentage'))
                if estimate is not None and estimate < 0 or duration is not None and duration < 0 or manager_pct is None or not 0 <= manager_pct <= 100:
                    raise ValueError('برآورد یا مدت معتبر نیست و درصد مدیر باید بین صفر تا صد باشد.')
                retention_text = request.form.get('retention_percent', '').strip()
                retention = _number(retention_text) or 0
                if amount is not None and amount < 0:
                    raise ValueError('مبلغ قرارداد نمی‌تواند منفی باشد.')
                if not 0 <= retention <= 100:
                    raise ValueError('درصد کسورات باید بین صفر تا ۱۰۰ باشد.')
                start_iso = _jalali_to_iso(request.form.get('start_date'))
                end_iso = _jalali_to_iso(request.form.get('end_date'))
                if start_iso and end_iso and end_iso < start_iso:
                    raise ValueError('تاریخ پایان باید پس از تاریخ شروع باشد.')
                selected_codes = sorted(set(code.strip() for code in request.form.getlist('wbs_codes') if code.strip()))
                allocation_by_code = {}
                if selected_codes:
                    marks = ','.join('?' for _ in selected_codes)
                    found_codes = {row['wbs_code'] for row in conn.execute(
                        f'SELECT wbs_code FROM project_wbs WHERE wbs_code IN ({marks})', selected_codes
                    ).fetchall()}
                    if found_codes != set(selected_codes):
                        raise ValueError('یکی از فعالیت‌های انتخاب‌شده در WBS این پروژه وجود ندارد.')
                    for code in selected_codes:
                        raw_share = request.form.get(f'wbs_share_{code}', '').strip()
                        share = _number(raw_share) if raw_share else None
                        if share is not None and (not math.isfinite(share) or not 0 <= share <= 100):
                            raise ValueError('سهم هر فعالیت باید بین صفر تا ۱۰۰ درصد باشد.')
                        allocation_by_code[code] = share
                    specified_shares = [value for value in allocation_by_code.values() if value is not None]
                    if sum(specified_shares) > 100.0001:
                        raise ValueError('جمع سهم‌های WBS در یک قرارداد نمی‌تواند از ۱۰۰٪ بیشتر شود.')
                values = (
                    request.form.get('contract_no', '').strip() or None,
                    category, contract_type, party_id, party_name, subject,
                    request.form.get('scope', '').strip(), amount, start_iso, end_iso,
                    request.form.get('payment_terms', '').strip(), retention, status,
                    request.form.get('notes', '').strip(), datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                )
                conn.execute('BEGIN IMMEDIATE')
                if contract_id:
                    changed = conn.execute('''UPDATE secondary_contracts SET contract_no=?, category=?, contract_type=?, party_id=?, party_name=?, subject=?, scope=?, amount=?, start_date=?, end_date=?, payment_terms=?, retention_percent=?, status=?, notes=?, updated_at=? WHERE id=?''', (*values, contract_id)).rowcount
                    if not changed:
                        raise ValueError('قرارداد فرعی برای ویرایش پیدا نشد.')
                    conn.execute('DELETE FROM secondary_contract_wbs WHERE contract_id=?', (contract_id,))
                    saved_id = contract_id
                    action = 'ویرایش قرارداد فرعی'
                    message = 'قرارداد فرعی ویرایش شد.'
                else:
                    cursor = conn.execute('''INSERT INTO secondary_contracts (contract_no, category, contract_type, party_id, party_name, subject, scope, amount, start_date, end_date, payment_terms, retention_percent, status, notes, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', (*values[:-1], values[-1], values[-1]))
                    saved_id = cursor.lastrowid
                    action = 'ثبت قرارداد فرعی'
                    message = 'قرارداد فرعی ثبت شد.'
                conn.executemany(
                    'INSERT INTO secondary_contract_wbs (contract_id, wbs_code, allocation_percent) VALUES (?, ?, ?)',
                    [(saved_id, code, allocation_by_code.get(code)) for code in selected_codes]
                )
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
        contracts = [dict(row) for row in conn.execute('SELECT * FROM secondary_contracts ORDER BY id DESC').fetchall()]
        linked_rows = conn.execute('SELECT contract_id, wbs_code, allocation_percent FROM secondary_contract_wbs ORDER BY wbs_code').fetchall()
        wbs_rows = [dict(row) for row in conn.execute('SELECT wbs_code, activity, unit, total_quantity FROM project_wbs ORDER BY sort_order, id').fetchall()]
        conn.close()
        links_by_contract = {}
        shares_by_contract = {}
        for link in linked_rows:
            links_by_contract.setdefault(link['contract_id'], []).append(link['wbs_code'])
            shares_by_contract.setdefault(link['contract_id'], {})[link['wbs_code']] = link['allocation_percent']
        for item in contracts:
            item['start_date_jalali'] = _iso_to_jalali(item['start_date'])
            item['end_date_jalali'] = _iso_to_jalali(item['end_date'])
            item['wbs_codes'] = links_by_contract.get(item['id'], [])
            item['wbs_share_by_code'] = shares_by_contract.get(item['id'], {})
        contract_id = request.args.get('edit', type=int)
        editing = next((item for item in contracts if item['id'] == contract_id), None)
        master = utils.get_auth_db_connection()
        try:
            party_rows = [dict(row) for row in master.execute('SELECT id, name, specialties, party_type FROM parties WHERE is_active=1 ORDER BY name COLLATE NOCASE').fetchall()]
        finally:
            master.close()
        visible_ids = {party['id'] for party in _party_visibility_context()}
        parties = [party for party in party_rows if party['id'] in visible_ids]
        return render_template('secondary_contracts.html', contracts=contracts, editing=editing,
            parties=parties, wbs_rows=wbs_rows, contract_types=CONTRACT_TYPES,
            categories=[('design', 'طراحی و مشاوره'), ('subcontract', 'پیمانکاری اجرایی'), ('supply', 'تأمین کالا و مصالح'), ('other', 'سایر')],
            statuses=[('draft', 'پیش‌نویس'), ('active', 'فعال'), ('suspended', 'متوقف'), ('completed', 'خاتمه‌یافته'), ('cancelled', 'لغوشده')])

