from datetime import datetime
import math
import sqlite3
import jdatetime
from flask import flash, redirect, render_template, request, session, url_for
import auth
import utils

RESOURCE_TYPES = [('material', 'مصالح'), ('labor', 'نیروی انسانی'), ('equipment', 'تجهیزات'), ('service', 'خدمات'), ('other', 'سایر')]
EXECUTION_STATUSES = [('reported', 'ثبت‌شده'), ('approved', 'تأییدشده'), ('rejected', 'ردشده')]
COST_STATUSES = [('planned', 'برنامه‌ریزی‌شده'), ('committed', 'متعهدشده'), ('incurred', 'تحقق‌یافته'), ('paid', 'پرداخت‌شده')]
PLAN_STATUSES = [('planned', 'برنامه‌ریزی‌شده'), ('in_progress', 'در حال اجرا'), ('blocked', 'متوقف'), ('completed', 'تکمیل‌شده')]


def _number(value, default=None):
    text = (value or '').strip().translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789'))
    text = text.replace(',', '').replace('٬', '').replace('٫', '.')
    if not text:
        return default
    number = float(text)
    if not math.isfinite(number):
        raise ValueError('عدد واردشده معتبر نیست.')
    return number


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


def _to_jalali(value):
    if not value:
        return ''
    try:
        return jdatetime.date.fromgregorian(date=datetime.strptime(value[:10], '%Y-%m-%d').date()).strftime('%Y/%m/%d')
    except (TypeError, ValueError):
        return value


def _sync_chapter_plan_dates(conn, chapter_code):
    """Set a chapter's schedule to the earliest child start and latest child end."""
    chapter_code = str(chapter_code).split('.')[0]
    dates = conn.execute("""
        SELECT MIN(ap.planned_start) AS planned_start, MAX(ap.planned_end) AS planned_end
        FROM project_wbs pw
        JOIN activity_plans ap ON ap.wbs_code = pw.wbs_code
        WHERE pw.wbs_code LIKE ? AND pw.wbs_code != ?
    """, (chapter_code + '.%', chapter_code)).fetchone()
    existing = conn.execute('SELECT id FROM activity_plans WHERE wbs_code=?', (chapter_code,)).fetchone()
    if existing:
        conn.execute('UPDATE activity_plans SET planned_start=?,planned_end=?,updated_at=? WHERE wbs_code=?',
                     (dates['planned_start'], dates['planned_end'], datetime.now().strftime('%Y-%m-%d %H:%M:%S'), chapter_code))
    elif dates['planned_start'] or dates['planned_end']:
        conn.execute("""INSERT INTO activity_plans (wbs_code,planned_start,planned_end,status,updated_at)
            VALUES (?,?,?,'planned',?)""", (chapter_code, dates['planned_start'], dates['planned_end'], datetime.now().strftime('%Y-%m-%d %H:%M:%S')))


def _check_wbs(conn, code, required=False):
    code = (code or '').strip() or None
    if required and not code:
        raise ValueError('فعالیت WBS را انتخاب کنید.')
    if code and not conn.execute('SELECT 1 FROM project_wbs WHERE wbs_code=?', (code,)).fetchone():
        raise ValueError('فعالیت انتخاب‌شده در WBS این پروژه پیدا نشد.')
    return code


def _financial_allocations(conn):
    """Return realized and paid amounts per WBS and unassigned, without duplicate contract postings."""
    valid_wbs = {row['wbs_code'] for row in conn.execute('SELECT wbs_code FROM project_wbs').fetchall()}
    contract_links = {}
    for row in conn.execute('SELECT contract_id, wbs_code, allocation_percent FROM secondary_contract_wbs').fetchall():
        contract_links.setdefault(row['contract_id'], []).append((row['wbs_code'], row['allocation_percent']))

    by_wbs = {}
    unallocated = {'actual': 0.0, 'paid': 0.0}
    contract_amounts = {}

    def add_direct(code, actual, paid):
        if code and code in valid_wbs:
            target = by_wbs.setdefault(code, {'actual': 0.0, 'paid': 0.0})
        else:
            target = unallocated
        target['actual'] += actual
        target['paid'] += paid

    def get_shares(code, contract_id):
        if code:
            return ([(code, 1.0)], 0.0) if code in valid_wbs else ([], 1.0)
        if not contract_id:
            return [], 1.0
        links = contract_links.get(contract_id, [])
        if len(links) == 1 and links[0][1] is None:
            return ([(links[0][0], 1.0)], 0.0) if links[0][0] in valid_wbs else ([], 1.0)
        percentages = [max(0.0, float(percent or 0)) for _, percent in links]
        total = sum(percentages)
        if total <= 0:
            return [], 1.0
        denominator = total if total > 100 else 100.0
        shares = [(links[i][0], percentages[i] / denominator) for i in range(len(links)) if percentages[i] > 0]
        remainder = 0.0 if total > 100 else max(0.0, (100.0 - total) / 100.0)
        return shares, remainder

    def add_contract_event(contract_id, code, source, amount):
        shares, remainder = get_shares(code, contract_id)
        ledger = contract_amounts.setdefault(contract_id, {'cost_actual': {}, 'cost_paid': {}, 'payment_paid': {}})
        def add_part(target_code, value):
            target_code = target_code if target_code in valid_wbs else None
            ledger[source][target_code] = ledger[source].get(target_code, 0.0) + value
        for wbs_code, fraction in shares:
            add_part(wbs_code, amount * fraction)
        if remainder > 0:
            add_part(None, amount * remainder)
        if not shares and remainder == 0:
            add_part(None, amount)

    for row in conn.execute('SELECT wbs_code, secondary_contract_id, amount, status FROM project_costs').fetchall():
        if row['status'] not in {'incurred', 'paid'}:
            continue
        amount = float(row['amount'] or 0)
        if row['secondary_contract_id']:
            add_contract_event(row['secondary_contract_id'], row['wbs_code'], 'cost_actual', amount)
            if row['status'] == 'paid':
                add_contract_event(row['secondary_contract_id'], row['wbs_code'], 'cost_paid', amount)
        else:
            add_direct(row['wbs_code'], amount, amount if row['status'] == 'paid' else 0.0)

    for row in conn.execute('SELECT secondary_contract_id, wbs_code, amount, status FROM contract_payments').fetchall():
        if row['status'] == 'paid':
            add_contract_event(row['secondary_contract_id'], row['wbs_code'], 'payment_paid', float(row['amount'] or 0))

    # Costs and payments for the same contract are two views of the same
    # obligation. Pick the larger recorded total, and use that source's WBS
    # distribution, instead of summing expense and settlement twice.
    for ledger in contract_amounts.values():
        cost_actual_total = sum(ledger['cost_actual'].values())
        payment_total = sum(ledger['payment_paid'].values())
        actual_distribution = ledger['cost_actual'] if cost_actual_total >= payment_total else ledger['payment_paid']
        cost_paid_total = sum(ledger['cost_paid'].values())
        paid_distribution = ledger['cost_paid'] if cost_paid_total >= payment_total else ledger['payment_paid']
        for code, amount in actual_distribution.items():
            target = by_wbs.setdefault(code, {'actual': 0.0, 'paid': 0.0}) if code else unallocated
            target['actual'] += amount
        for code, amount in paid_distribution.items():
            target = by_wbs.setdefault(code, {'actual': 0.0, 'paid': 0.0}) if code else unallocated
            target['paid'] += amount

    for row in conn.execute('SELECT wbs_code, total_amount, worker_count FROM daily_workers').fetchall():
        try:
            has_workers = int(row['worker_count'] or 0) > 0
        except (TypeError, ValueError):
            has_workers = False
        if has_workers:
            add_direct(row['wbs_code'], float(row['total_amount'] or 0), 0.0)

    petty_links = {}
    overpaid_receipt_count = 0
    overpaid_receipt_amount = 0.0
    for row in conn.execute('SELECT petty_cash_id, wbs_code, wbs_coverage_percent FROM petty_cash_wbs').fetchall():
        petty_links.setdefault(row['petty_cash_id'], []).append((row['wbs_code'], float(row['wbs_coverage_percent'] or 0)))
    for receipt in conn.execute('SELECT id, total_amount, paid_amount FROM petty_cash').fetchall():
        links = petty_links.get(receipt['id'], [])
        total_percent = sum(max(0.0, percent) for _, percent in links)
        # Percentages describe each item's coverage, and act as relative
        # weights for splitting this receipt's one total amount. Normalize
        # every positive set of weights so the receipt is counted exactly once.
        denominator = total_percent
        actual_amount = float(receipt['total_amount'] or 0)
        raw_paid_amount = float(receipt['paid_amount'] or 0)
        if actual_amount >= 0:
            if raw_paid_amount > actual_amount:
                overpaid_receipt_count += 1
                overpaid_receipt_amount += raw_paid_amount - actual_amount
                # A recorded payment is a confirmed cash outflow; until the
                # receipt total is corrected, it is the minimum realized cost.
                actual_amount = raw_paid_amount
            paid_amount = max(0.0, raw_paid_amount)
        else:
            if raw_paid_amount > 0:
                overpaid_receipt_count += 1
                overpaid_receipt_amount += raw_paid_amount
            paid_amount = 0.0
        if denominator > 0:
            for code, percent in links:
                fraction = max(0.0, percent) / denominator
                add_direct(code, actual_amount * fraction, paid_amount * fraction)
        else:
            # No positive WBS weights: keep the complete receipt unallocated.
            unallocated['actual'] += actual_amount
            unallocated['paid'] += paid_amount

    return {'by_wbs': by_wbs, 'unallocated_actual': unallocated['actual'], 'unallocated_paid': unallocated['paid'], 'overpaid_receipt_count': overpaid_receipt_count, 'overpaid_receipt_amount': overpaid_receipt_amount}


def init_delivery_routes(app):
    @app.route('/estimates', methods=['GET'])
    @auth.login_required
    def estimates():
        if not auth.has_permission('estimates.view'):
            return 'Access Denied', 403
        conn = utils.get_db_connection()
        try:
            versions = [dict(r) for r in conn.execute('SELECT * FROM estimate_versions ORDER BY id DESC').fetchall()]
            version_id = request.args.get('version_id', type=int)
            active = next((v for v in versions if v['status'] == 'active'), None)
            selected = next((v for v in versions if v['id'] == version_id), None) or active or (versions[0] if versions else None)
            items = []
            if selected:
                items = [dict(r) for r in conn.execute('''SELECT ei.*, pw.activity FROM estimate_items ei LEFT JOIN project_wbs pw ON pw.wbs_code=ei.wbs_code WHERE ei.version_id=? ORDER BY COALESCE(pw.sort_order, 999999), ei.id''', (selected['id'],)).fetchall()]
                for item in items:
                    item['estimated_amount'] = item['quantity'] * (1 + item['waste_percent'] / 100) * item['unit_price']
            wbs_rows = [dict(r) for r in conn.execute('SELECT wbs_code, activity, unit, total_quantity FROM project_wbs ORDER BY sort_order, id').fetchall()]
        finally:
            conn.close()
        master = utils.get_auth_db_connection()
        try:
            parties = [dict(r) for r in master.execute('SELECT id, name FROM parties WHERE is_active=1 ORDER BY name').fetchall()]
        finally:
            master.close()
        return render_template('estimates.html', versions=versions, selected=selected, items=items, wbs_rows=wbs_rows,
            parties=parties, resource_types=RESOURCE_TYPES)

    @app.route('/estimates/versions', methods=['POST'])
    @auth.login_required
    def create_estimate_version():
        if not auth.has_permission('estimates.create'):
            return 'Access Denied', 403
        conn = utils.get_db_connection()
        try:
            version_no = request.form.get('version_no', '').strip()
            title = request.form.get('title', '').strip()
            status = request.form.get('status', 'draft')
            if not version_no or not title or status not in {'draft', 'active'}:
                raise ValueError('شماره، عنوان و وضعیت معتبر نسخه را وارد کنید.')
            effective = _jalali_to_iso(request.form.get('effective_date'))
            if status == 'active':
                conn.execute("UPDATE estimate_versions SET status='archived' WHERE status='active'")
            conn.execute('INSERT INTO estimate_versions (version_no,title,status,effective_date,notes,created_at) VALUES (?,?,?,?,?,?)',
                (version_no, title, status, effective, request.form.get('notes','').strip(), datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
            conn.commit()
            flash('نسخهٔ برآورد ساخته شد.', 'success')
        except (ValueError, sqlite3.IntegrityError) as error:
            conn.rollback(); flash(str(error) if isinstance(error, ValueError) else 'شمارهٔ نسخه تکراری است.', 'error')
        finally:
            conn.close()
        return redirect(url_for('estimates'))

    @app.route('/estimates/versions/<int:version_id>/activate', methods=['POST'])
    @auth.login_required
    def activate_estimate_version(version_id):
        if not auth.has_permission('estimates.edit'):
            return 'Access Denied', 403
        conn = utils.get_db_connection()
        try:
            if not conn.execute('SELECT 1 FROM estimate_versions WHERE id=?', (version_id,)).fetchone():
                flash('نسخهٔ برآورد پیدا نشد.', 'error')
            elif not conn.execute('SELECT 1 FROM estimate_items WHERE version_id=? LIMIT 1', (version_id,)).fetchone():
                flash('برای فعال‌سازی، دست‌کم یک ردیف برآورد ثبت کنید.', 'error')
            else:
                conn.execute("UPDATE estimate_versions SET status='archived' WHERE status='active'")
                conn.execute("UPDATE estimate_versions SET status='active' WHERE id=?", (version_id,))
                conn.commit(); flash('این نسخه مبنای فعلی برآورد شد.', 'success')
        finally:
            conn.close()
        return redirect(url_for('estimates', version_id=version_id))

    @app.route('/estimates/items', methods=['POST'])
    @auth.login_required
    def save_estimate_item():
        item_id = request.form.get('item_id', type=int)
        permission = 'estimates.edit' if item_id else 'estimates.create'
        if not auth.has_permission(permission):
            return 'Access Denied', 403
        conn = utils.get_db_connection()
        try:
            version_id = request.form.get('version_id', type=int)
            version = conn.execute('SELECT status FROM estimate_versions WHERE id=?', (version_id,)).fetchone()
            if not version or version['status'] != 'draft':
                raise ValueError('فقط نسخهٔ پیش‌نویس قابل ویرایش است؛ برای تغییر نسخهٔ فعال، نسخهٔ جدید بسازید.')
            wbs_code = _check_wbs(conn, request.form.get('wbs_code'), required=True)
            description = request.form.get('description', '').strip()
            resource_type = request.form.get('resource_type', 'other')
            quantity = _number(request.form.get('quantity'), 0)
            waste = _number(request.form.get('waste_percent'), 0)
            unit_price = _number(request.form.get('unit_price'), 0)
            if not description or resource_type not in dict(RESOURCE_TYPES) or quantity < 0 or unit_price < 0 or not 0 <= waste <= 100:
                raise ValueError('شرح، نوع منبع، مقدار، نرخ یا پرت معتبر نیست.')
            values=(version_id,wbs_code,request.form.get('item_code','').strip(),description,resource_type,request.form.get('unit','').strip(),quantity,waste,unit_price,request.form.get('supplier_party_id',type=int),request.form.get('notes','').strip())
            if item_id:
                cur=conn.execute('''UPDATE estimate_items SET version_id=?,wbs_code=?,item_code=?,description=?,resource_type=?,unit=?,quantity=?,waste_percent=?,unit_price=?,supplier_party_id=?,notes=? WHERE id=?''',(*values,item_id))
                if not cur.rowcount: raise ValueError('ردیف متره و برآورد پیدا نشد.')
            else:
                conn.execute('''INSERT INTO estimate_items (version_id,wbs_code,item_code,description,resource_type,unit,quantity,waste_percent,unit_price,supplier_party_id,notes,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',(*values,datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
            conn.commit(); flash('ردیف برآورد ذخیره شد.', 'success')
        except (ValueError, sqlite3.IntegrityError) as error:
            conn.rollback(); flash(str(error) if isinstance(error,ValueError) else 'ذخیرهٔ ردیف انجام نشد.', 'error')
        finally:
            conn.close()
        return redirect(url_for('estimates', version_id=request.form.get('version_id', type=int)))

    @app.route('/estimates/items/<int:item_id>/delete', methods=['POST'])
    @auth.login_required
    def delete_estimate_item(item_id):
        if not auth.has_permission('estimates.edit'):
            return 'Access Denied', 403
        conn=utils.get_db_connection()
        try:
            row=conn.execute('SELECT ei.version_id,ev.status FROM estimate_items ei JOIN estimate_versions ev ON ev.id=ei.version_id WHERE ei.id=?',(item_id,)).fetchone()
            if row and row['status']=='draft':
                conn.execute('DELETE FROM estimate_items WHERE id=?',(item_id,)); conn.commit(); flash('ردیف از نسخهٔ پیش‌نویس حذف شد.','success')
            else: flash('ردیف نسخهٔ فعال یا بایگانی‌شده حذف نمی‌شود.','error')
            version_id=row['version_id'] if row else None
        finally: conn.close()
        return redirect(url_for('estimates', version_id=version_id))

    @app.route('/activity_plans', methods=['GET','POST'])
    @auth.login_required
    def activity_plans():
        conn=utils.get_db_connection()
        if request.method=='POST':
            if not auth.has_permission('plans.edit'):
                conn.close(); return 'Access Denied',403
            try:
                action=request.form.get('action','save_plan')
                code=_check_wbs(conn,request.form.get('wbs_code'),required=True)
                if action=='save_plan':
                    is_chapter = '.' not in str(code)
                    start = None if is_chapter else _jalali_to_iso(request.form.get('planned_start'))
                    end = None if is_chapter else _jalali_to_iso(request.form.get('planned_end'))
                    status=request.form.get('status','planned')
                    if status not in dict(PLAN_STATUSES) or start and end and end<start: raise ValueError('وضعیت یا بازهٔ زمانی برنامه معتبر نیست.')
                    conn.execute('''INSERT INTO activity_plans (wbs_code,planned_start,planned_end,status,notes,updated_at) VALUES (?,?,?,?,?,?) ON CONFLICT(wbs_code) DO UPDATE SET planned_start=CASE WHEN instr(excluded.wbs_code,'.')=0 THEN activity_plans.planned_start ELSE excluded.planned_start END,planned_end=CASE WHEN instr(excluded.wbs_code,'.')=0 THEN activity_plans.planned_end ELSE excluded.planned_end END,status=excluded.status,notes=excluded.notes,updated_at=excluded.updated_at''',(code,start,end,status,request.form.get('notes','').strip(),datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
                    _sync_chapter_plan_dates(conn, code)
                    message='برنامهٔ فعالیت ذخیره شد.'
                elif action in {'add_resource','edit_resource'}:
                    resource_id=request.form.get('resource_id',type=int)
                    if action=='edit_resource' and not resource_id: raise ValueError('منبع برای ویرایش مشخص نشده است.')
                    rtype=request.form.get('resource_type','other'); name=request.form.get('resource_name','').strip()
                    qty=_number(request.form.get('quantity'),0); rate=_number(request.form.get('unit_price'),0)
                    if rtype not in dict(RESOURCE_TYPES) or not name or qty<0 or rate<0: raise ValueError('مشخصات منبع معتبر نیست.')
                    values=(code,rtype,name,request.form.get('unit','').strip(),qty,rate,request.form.get('resource_notes','').strip())
                    if action=='edit_resource':
                        changed=conn.execute('UPDATE plan_resources SET wbs_code=?,resource_type=?,resource_name=?,unit=?,quantity=?,unit_price=?,notes=? WHERE id=?',(*values,resource_id)).rowcount
                        if not changed: raise ValueError('منبع برنامه پیدا نشد.')
                    else:
                        if not conn.execute('SELECT 1 FROM activity_plans WHERE wbs_code=?',(code,)).fetchone(): raise ValueError('ابتدا زمان‌بندی فعالیت را ذخیره کنید.')
                        conn.execute('INSERT INTO plan_resources (wbs_code,resource_type,resource_name,unit,quantity,unit_price,notes,created_at) VALUES (?,?,?,?,?,?,?,?)',(*values,datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
                    message='منبع برنامه ذخیره شد.'
                elif action=='delete_resource':
                    conn.execute('DELETE FROM plan_resources WHERE id=? AND wbs_code=?',(request.form.get('resource_id',type=int),code)); message='منبع از برنامه حذف شد.'
                else: raise ValueError('عملیات معتبر نیست.')
                conn.commit(); flash(message,'success')
            except (ValueError,sqlite3.IntegrityError) as error:
                conn.rollback(); flash(str(error) if isinstance(error,ValueError) else 'ذخیرهٔ برنامه انجام نشد.','error')
            finally: conn.close()
            return redirect(url_for('activity_plans'))
        if not auth.has_permission('plans.view'):
            conn.close(); return 'Access Denied',403
        chapter_codes = [row['wbs_code'] for row in conn.execute("SELECT wbs_code FROM project_wbs WHERE instr(wbs_code,'.')=0").fetchall()]
        for chapter_code in chapter_codes:
            _sync_chapter_plan_dates(conn, chapter_code)
        conn.commit()
        rows=[dict(r) for r in conn.execute('''SELECT pw.wbs_code,pw.activity,pw.unit,pw.total_quantity,ap.planned_start,ap.planned_end,ap.status,ap.notes FROM project_wbs pw LEFT JOIN activity_plans ap ON ap.wbs_code=pw.wbs_code ORDER BY pw.sort_order,pw.id''').fetchall()]
        groups_by_code = {}
        for row in rows:
            row['planned_start_jalali']=_to_jalali(row['planned_start']); row['planned_end_jalali']=_to_jalali(row['planned_end'])
            row['resources']=[dict(x) for x in conn.execute('SELECT * FROM plan_resources WHERE wbs_code=? ORDER BY id',(row['wbs_code'],)).fetchall()]
            top_code = str(row['wbs_code']).split('.')[0]
            group = groups_by_code.setdefault(top_code, {
                'wbs_code': top_code, 'activity': f'سرفصل عملیات {top_code}', 'rows': []
            })
            if str(row['wbs_code']) == top_code and row['activity']:
                group['activity'] = row['activity']
            row['is_chapter'] = str(row['wbs_code']) == top_code
            group['rows'].append(row)
        conn.close()
        return render_template('activity_plans.html',groups=list(groups_by_code.values()),resource_types=RESOURCE_TYPES,plan_statuses=PLAN_STATUSES)

    @app.route('/executions',methods=['GET','POST'])
    @auth.login_required
    def executions():
        conn=utils.get_db_connection()
        if request.method=='POST':
            record_id=request.form.get('record_id',type=int); permission='executions.edit' if record_id else 'executions.create'
            if not auth.has_permission(permission): conn.close(); return 'Access Denied',403
            try:
                code=_check_wbs(conn,request.form.get('wbs_code'),required=True)
                actual_date=_jalali_to_iso(request.form.get('actual_date'))
                executor_type=request.form.get('executor_type','manual')
                if executor_type not in {'manual','party','secondary_contract','daily_worker'}: raise ValueError('نوع اجراکننده معتبر نیست.')
                party_id=request.form.get('party_id',type=int); contract_id=request.form.get('secondary_contract_id',type=int)
                executor=request.form.get('executor_name','').strip()
                if executor_type=='party' and party_id:
                    m=utils.get_auth_db_connection()
                    try: party=m.execute('SELECT name FROM parties WHERE id=? AND is_active=1',(party_id,)).fetchone()
                    finally: m.close()
                    if not party: raise ValueError('متعامل فعال انتخاب کنید.')
                    executor=party['name']
                elif executor_type=='secondary_contract' and contract_id:
                    c=conn.execute('SELECT party_name FROM secondary_contracts WHERE id=?',(contract_id,)).fetchone()
                    if not c: raise ValueError('قرارداد فرعی پیدا نشد.')
                    executor=c['party_name']
                qty=_number(request.form.get('quantity')); rate=_number(request.form.get('unit_price'),0)
                description=request.form.get('description','').strip()
                if not actual_date or not executor or not description or qty is None or qty<=0 or rate<0: raise ValueError('تاریخ، اجراکننده، شرح و مقدار معتبر لازم است.')
                amount=qty*rate
                vals=(code,actual_date,executor_type,executor,party_id,contract_id,description,qty,request.form.get('unit','').strip(),rate,amount,request.form.get('notes','').strip())
                if record_id:
                    current=conn.execute('SELECT status FROM execution_records WHERE id=?',(record_id,)).fetchone()
                    if not current or current['status']=='approved': raise ValueError('رکورد تأییدشده را نمی‌توان ویرایش کرد.')
                    conn.execute('''UPDATE execution_records SET wbs_code=?,actual_date=?,executor_type=?,executor_name=?,party_id=?,secondary_contract_id=?,description=?,quantity=?,unit=?,unit_price=?,amount=?,notes=? WHERE id=?''',(*vals,record_id))
                else:
                    conn.execute('''INSERT INTO execution_records (wbs_code,actual_date,executor_type,executor_name,party_id,secondary_contract_id,description,quantity,unit,unit_price,amount,status,notes,created_by,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,'reported',?,?,?)''',(*vals,session['user']['username'],datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
                conn.commit(); flash('گزارش اجرای فعالیت ذخیره شد.','success')
            except (ValueError,sqlite3.IntegrityError) as error:
                conn.rollback(); flash(str(error) if isinstance(error,ValueError) else 'ذخیرهٔ گزارش اجرا انجام نشد.','error')
            finally: conn.close()
            return redirect(url_for('executions'))
        if not auth.has_permission('executions.view'):
            conn.close(); return 'Access Denied',403
        wbs_rows=[dict(r) for r in conn.execute('SELECT wbs_code,activity,unit,total_quantity FROM project_wbs ORDER BY sort_order,id').fetchall()]
        records=[dict(r) for r in conn.execute('SELECT e.*,pw.activity FROM execution_records e LEFT JOIN project_wbs pw ON pw.wbs_code=e.wbs_code ORDER BY e.actual_date DESC,e.id DESC LIMIT 300').fetchall()]
        conn.close()
        for row in records: row['actual_date_jalali']=_to_jalali(row['actual_date'])
        mid=utils.get_auth_db_connection()
        try: parties=[dict(r) for r in mid.execute('SELECT id,name FROM parties WHERE is_active=1 ORDER BY name').fetchall()]
        finally: mid.close()
        conn=utils.get_db_connection()
        try:
            contracts=[dict(r) for r in conn.execute("SELECT id,contract_no,party_name,subject FROM secondary_contracts WHERE status IN ('active','draft') ORDER BY id DESC").fetchall()]
        finally: conn.close()
        record_id=request.args.get('edit',type=int); editing=next((r for r in records if r['id']==record_id),None)
        if editing: editing['actual_date_jalali']=_to_jalali(editing['actual_date'])
        return render_template('executions.html',wbs_rows=wbs_rows,records=records,parties=parties,contracts=contracts,editing=editing,statuses=dict(EXECUTION_STATUSES))

    @app.route('/executions/<int:record_id>/review',methods=['POST'])
    @auth.login_required
    def review_execution(record_id):
        if not auth.has_permission('executions.approve'): return 'Access Denied',403
        status=request.form.get('status')
        if status not in {'approved','rejected'}: return 'Invalid status',400
        conn=utils.get_db_connection()
        try:
            changed=conn.execute("UPDATE execution_records SET status=? WHERE id=? AND status='reported'",(status,record_id)).rowcount
            if changed: conn.commit(); flash('وضعیت گزارش اجرا ثبت شد.','success')
            else: flash('گزارش اجرا پیدا نشد یا قبلاً بررسی شده است.','error')
        finally: conn.close()
        return redirect(url_for('executions'))

    @app.route('/project_costs',methods=['GET','POST'])
    @auth.login_required
    def project_costs():
        conn=utils.get_db_connection()
        if request.method=='POST':
            action=request.form.get('action','cost')
            if not auth.has_permission('project_costs.edit' if request.form.get('cost_id') or action=='payment_update' else 'project_costs.create'):
                conn.close(); return 'Access Denied',403
            try:
                if action=='cost':
                    cost_id=request.form.get('cost_id',type=int)
                    day=_jalali_to_iso(request.form.get('cost_date')); code=_check_wbs(conn,request.form.get('wbs_code'))
                    category=request.form.get('cost_type','other'); description=request.form.get('description','').strip()
                    amount=_number(request.form.get('amount')); status=request.form.get('status','incurred')
                    if not day or category not in dict(RESOURCE_TYPES) or status not in dict(COST_STATUSES) or not description or amount is None or amount<0: raise ValueError('تاریخ، شرح، دسته، وضعیت و مبلغ هزینه را بررسی کنید.')
                    party_id=request.form.get('party_id',type=int); party_name=request.form.get('party_name','').strip()
                    if party_id:
                        m=utils.get_auth_db_connection()
                        try: party=m.execute('SELECT name FROM parties WHERE id=?',(party_id,)).fetchone()
                        finally: m.close()
                        if not party: raise ValueError('متعامل پیدا نشد.')
                        party_name=party['name']
                    contract_id=request.form.get('secondary_contract_id',type=int)
                    vals=(day,code,category,description,party_id,party_name or None,contract_id,amount,status,request.form.get('notes','').strip())
                    if cost_id:
                        conn.execute('''UPDATE project_costs SET cost_date=?,wbs_code=?,cost_type=?,description=?,party_id=?,party_name=?,secondary_contract_id=?,amount=?,status=?,notes=?,updated_at=? WHERE id=?''',(*vals,datetime.now().strftime('%Y-%m-%d %H:%M:%S'),cost_id))
                    else:
                        conn.execute('''INSERT INTO project_costs (cost_date,wbs_code,cost_type,description,party_id,party_name,secondary_contract_id,amount,status,notes,created_by,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',(*vals,session['user']['username'],datetime.now().strftime('%Y-%m-%d %H:%M:%S'),datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
                    conn.commit(); flash('هزینهٔ پروژه ذخیره شد.','success')
                elif action in {'payment','payment_update'}:
                    pay_id=request.form.get('payment_id',type=int); contract_id=request.form.get('secondary_contract_id',type=int)
                    contract=conn.execute('SELECT id,amount FROM secondary_contracts WHERE id=?',(contract_id,)).fetchone()
                    if not contract: raise ValueError('قرارداد فرعی را انتخاب کنید.')
                    day=_jalali_to_iso(request.form.get('payment_date')); amount=_number(request.form.get('payment_amount'))
                    status=request.form.get('payment_status','planned')
                    if not day or amount is None or amount<=0 or status not in {'planned','paid'}: raise ValueError('تاریخ، مبلغ و وضعیت پرداخت معتبر لازم است.')
                    prior=conn.execute('SELECT COALESCE(SUM(amount),0) FROM contract_payments WHERE secondary_contract_id=? AND id!=COALESCE(?, -1)',(contract_id,pay_id)).fetchone()[0]
                    if contract['amount'] is not None and prior+amount>contract['amount']:
                        raise ValueError('جمع برنامه و پرداخت‌ها از مبلغ قرارداد بیشتر می‌شود.')
                    code=_check_wbs(conn,request.form.get('payment_wbs_code'))
                    if code and not conn.execute('SELECT 1 FROM secondary_contract_wbs WHERE contract_id=? AND wbs_code=?',(contract_id,code)).fetchone(): raise ValueError('فعالیت WBS انتخاب‌شده به این قرارداد متصل نیست.')
                    vals=(contract_id,day,code,amount,status,request.form.get('reference_no','').strip(),request.form.get('payment_notes','').strip())
                    if action=='payment_update' and pay_id:
                        conn.execute('UPDATE contract_payments SET secondary_contract_id=?,payment_date=?,wbs_code=?,amount=?,status=?,reference_no=?,notes=? WHERE id=?',(*vals,pay_id))
                    else:
                        conn.execute('INSERT INTO contract_payments (secondary_contract_id,payment_date,wbs_code,amount,status,reference_no,notes,created_by,created_at) VALUES (?,?,?,?,?,?,?,?,?)',(*vals,session['user']['username'],datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
                    conn.commit(); flash('برنامه یا سابقهٔ پرداخت پیمانکار ذخیره شد.','success')
                else: raise ValueError('نوع عملیات مشخص نیست.')
            except (ValueError,sqlite3.IntegrityError) as error:
                conn.rollback(); flash(str(error) if isinstance(error,ValueError) else 'ذخیره انجام نشد.','error')
            finally: conn.close()
            return redirect(url_for('project_costs'))
        if not auth.has_permission('project_costs.view'):
            conn.close(); return 'Access Denied',403
        costs=[dict(r) for r in conn.execute('SELECT * FROM project_costs ORDER BY cost_date DESC,id DESC').fetchall()]
        for r in costs: r['cost_date_jalali']=_to_jalali(r['cost_date'])
        payments=[dict(r) for r in conn.execute('''SELECT cp.*,sc.party_name,sc.subject FROM contract_payments cp JOIN secondary_contracts sc ON sc.id=cp.secondary_contract_id ORDER BY cp.payment_date DESC,cp.id DESC''').fetchall()]
        for r in payments: r['payment_date_jalali']=_to_jalali(r['payment_date'])
        contracts=[dict(r) for r in conn.execute('SELECT id,contract_no,party_name,subject,amount,status FROM secondary_contracts ORDER BY id DESC').fetchall()]
        wbs_rows=[dict(r) for r in conn.execute('SELECT wbs_code,activity FROM project_wbs ORDER BY sort_order,id').fetchall()]
        conn.close()
        master=utils.get_auth_db_connection()
        try: parties=[dict(r) for r in master.execute('SELECT id,name FROM parties WHERE is_active=1 ORDER BY name').fetchall()]
        finally: master.close()
        cost_id=request.args.get('edit',type=int); editing=next((r for r in costs if r['id']==cost_id),None)
        return render_template('project_costs.html',costs=costs,payments=payments,contracts=contracts,wbs_rows=wbs_rows,parties=parties,editing=editing,cost_types=RESOURCE_TYPES,cost_statuses=COST_STATUSES)

    @app.route('/project_reports')
    @auth.login_required
    def project_management_reports():
        if not auth.has_permission('project_management_reports.view'): return 'Access Denied',403
        conn=utils.get_db_connection()
        try:
            version=conn.execute("SELECT * FROM estimate_versions WHERE status='active' ORDER BY id DESC LIMIT 1").fetchone()
            estimate_by={}
            if version:
                for r in conn.execute('SELECT wbs_code,SUM(quantity*(1+waste_percent/100)*unit_price) total FROM estimate_items WHERE version_id=? AND wbs_code IS NOT NULL GROUP BY wbs_code',(version['id'],)).fetchall(): estimate_by[r['wbs_code']]=r['total'] or 0
            exec_by={r['wbs_code']:dict(r) for r in conn.execute("SELECT wbs_code,SUM(quantity) qty,SUM(amount) earned FROM execution_records WHERE status='approved' AND wbs_code IS NOT NULL GROUP BY wbs_code").fetchall()}
            receipt_coverage_by={r['wbs_code']:r['coverage'] or 0 for r in conn.execute("SELECT wbs_code,SUM(MAX(0,COALESCE(wbs_coverage_percent,0))) coverage FROM petty_cash_wbs WHERE wbs_code IS NOT NULL AND wbs_code!='' GROUP BY wbs_code").fetchall()}
            financials=_financial_allocations(conn)
            cost_by=financials['by_wbs']
            rows=[dict(r) for r in conn.execute('''SELECT pw.*,ap.planned_start,ap.planned_end,ap.status plan_status,ap.notes plan_notes FROM project_wbs pw LEFT JOIN activity_plans ap ON ap.wbs_code=pw.wbs_code ORDER BY pw.sort_order,pw.id''').fetchall()]
            total_weight=sum((r['weight_percent'] or 0) for r in rows)
            physical=0; estimate_total=0; actual_total=0; paid_total=0; earned_total=0
            for row in rows:
                planned_qty=row['total_quantity'] or 0; execution=exec_by.get(row['wbs_code'],{})
                executed=execution.get('qty') or 0
                manual=row.get('manual_progress_percent')
                if manual is not None:
                    ratio=min(100,max(0,manual))
                elif row.get('plan_status')=='completed':
                    ratio=100
                else:
                    execution_ratio=min(100,executed*100/planned_qty) if planned_qty>0 else 0
                    receipt_ratio=min(100,receipt_coverage_by.get(row['wbs_code'],0))
                    # Receipt coverage and approved quantities may describe the
                    # same work, so take the greater value instead of adding.
                    ratio=max(execution_ratio,receipt_ratio)
                row['executed_quantity']=executed; row['physical_percent']=ratio
                row['weighted_progress']=(row['weight_percent'] or 0)*ratio/100
                row['estimate_amount']=estimate_by.get(row['wbs_code'],0)
                financial=cost_by.get(row['wbs_code'],{'actual':0,'paid':0,'committed':0})
                row['actual_cost']=financial.get('actual') or 0; row['paid_cost']=financial.get('paid') or 0; row['committed_cost']=financial.get('committed') or 0
                row['earned_amount']=execution.get('earned') or 0
                row['financial_progress_percent']=row['earned_amount']*100/row['estimate_amount'] if row['estimate_amount']>0 else 0
                row['planned_start_jalali']=_to_jalali(row['planned_start']); row['planned_end_jalali']=_to_jalali(row['planned_end'])
                physical+=row['weighted_progress']; estimate_total+=row['estimate_amount']; actual_total+=row['actual_cost']; paid_total+=row['paid_cost']; earned_total+=row['earned_amount']
            contract_total=conn.execute("SELECT COALESCE(SUM(amount),0) FROM secondary_contracts WHERE status IN ('active','suspended')").fetchone()[0]
            manual_commit=conn.execute("SELECT COALESCE(SUM(amount),0) FROM project_costs WHERE status='committed'").fetchone()[0]
            next_rows=[dict(r) for r in conn.execute("SELECT pw.activity,pw.wbs_code,ap.planned_start,ap.status FROM activity_plans ap JOIN project_wbs pw ON pw.wbs_code=ap.wbs_code WHERE ap.status!='completed' ORDER BY CASE WHEN ap.planned_start IS NULL THEN 1 ELSE 0 END,ap.planned_start,pw.sort_order LIMIT 5").fetchall()]
            for r in next_rows:
                r['planned_start_jalali']=_to_jalali(r['planned_start'])
                r['resources']=[dict(x) for x in conn.execute('SELECT resource_type,resource_name,unit,quantity,unit_price FROM plan_resources WHERE wbs_code=? ORDER BY id',(r['wbs_code'],)).fetchall()]
                r['resource_estimate']=sum((x['quantity'] or 0)*(x['unit_price'] or 0) for x in r['resources'])
            unallocated_actual=financials['unallocated_actual']
            unallocated_paid=financials['unallocated_paid']
            remaining_debt_total=conn.execute('SELECT COALESCE(SUM(remaining_amount),0) FROM petty_cash').fetchone()[0]
            overpaid_receipt_count=financials['overpaid_receipt_count']
            overpaid_receipt_amount=financials['overpaid_receipt_amount']
            wbs_actual_total=sum(row['actual_cost'] for row in rows)
            wbs_paid_total=sum(row['paid_cost'] for row in rows)
            actual_total=wbs_actual_total+unallocated_actual
            non_wbs_actual=actual_total-wbs_actual_total
            paid_total=wbs_paid_total+unallocated_paid
        finally: conn.close()
        return render_template('project_management_reports.html',rows=rows,physical=physical,total_weight=total_weight,estimate_total=estimate_total,actual_total=actual_total,paid_total=paid_total,earned_total=earned_total,earned_percent=earned_total*100/estimate_total if estimate_total>0 else 0,actual_cost_percent=actual_total*100/estimate_total if estimate_total>0 else 0,commitment_total=contract_total+manual_commit,next_rows=next_rows,estimate_version=dict(version) if version else None,unallocated_actual=unallocated_actual,unallocated_paid=unallocated_paid,wbs_actual_total=wbs_actual_total,wbs_paid_total=wbs_paid_total,overpaid_receipt_count=overpaid_receipt_count,overpaid_receipt_amount=overpaid_receipt_amount,non_wbs_actual=non_wbs_actual,remaining_debt_total=remaining_debt_total)
