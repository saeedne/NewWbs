from datetime import datetime
import math
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import os
import sqlite3
import jdatetime
import io
from flask import Response, flash, redirect, render_template, request, send_file, session, url_for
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


def _round_estimate_value(value):
    """Store estimate quantities and unit prices to two decimal places."""
    try:
        return float(Decimal(str(value)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError('مقدار یا قیمت واحد باید عدد معتبر باشد.')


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


def _project_report_excel(context):
    import xlsxwriter

    output = io.BytesIO()
    workbook = xlsxwriter.Workbook(output, {'in_memory': True})
    title_format = workbook.add_format({'bold': True, 'font_size': 14, 'font_color': '#1F3A5F'})
    header_format = workbook.add_format({'bold': True, 'bg_color': '#DCE6F1', 'border': 1, 'text_wrap': True})
    text_format = workbook.add_format({'border': 1, 'text_wrap': True})
    money_format = workbook.add_format({'border': 1, 'num_format': '#,##0;[Red]-#,##0'})
    number_format = workbook.add_format({'border': 1, 'num_format': '#,##0.####'})
    percent_format = workbook.add_format({'border': 1, 'num_format': '0.0"%"'})
    total_format = workbook.add_format({'bold': True, 'top': 1, 'num_format': '#,##0;[Red]-#,##0'})

    summary = workbook.add_worksheet('خلاصه')
    summary.write_string(0, 0, 'گزارش یکپارچه پروژه', title_format)
    summary.write_string(1, 0, 'پروژه', header_format)
    summary.write_string(1, 1, str(context.get('project_name') or ''), text_format)
    summary.write_string(2, 0, 'نسخهٔ برآورد فعال', header_format)
    version = context.get('estimate_version') or {}
    summary.write_string(2, 1, f"{version.get('version_no', '—')} — {version.get('title', '')}" if version else 'نسخهٔ فعالی ثبت نشده است.', text_format)
    summary.write_string(4, 0, 'شاخص', header_format)
    summary.write_string(4, 1, 'مقدار', header_format)
    summary_rows = [
        ('پیشرفت فیزیکی وزنی', context['physical'], percent_format),
        ('جمع برآورد فعال (ریال)', context['estimate_total'], money_format),
        ('پیشرفت مالی بر مبنای ارزش کار (ریال)', context['earned_total'], money_format),
        ('درصد پیشرفت مالی', context['earned_percent'], percent_format),
        ('کل هزینه پروژه تاکنون (ریال)', context['actual_total'], money_format),
        ('پرداخت ثبت‌شده (ریال)', context['paid_total'], money_format),
        ('هزینه‌های متصل به WBS (ریال)', context['wbs_actual_total'], money_format),
        ('هزینه‌های جانبی و غیر از WBS (ریال)', context['non_wbs_actual'], money_format),
        ('پرداخت بدون تخصیص WBS (ریال)', context['unallocated_paid'], money_format),
        ('مانده بدهی روز (ریال)', context['remaining_debt_total'], money_format),
        ('تعهدات ثبت‌شده (ریال)', context['commitment_total'], money_format),
        ('رسیدهای دارای پرداخت بیش از مبلغ کل', context['overpaid_receipt_count'], number_format),
        ('مجموع پرداخت مازاد رسیدها (ریال)', context['overpaid_receipt_amount'], money_format),
    ]
    for index, (label, value, cell_format) in enumerate(summary_rows, start=5):
        summary.write_string(index, 0, label, text_format)
        if isinstance(value, (int, float)):
            summary.write_number(index, 1, value, cell_format)
        else:
            summary.write_string(index, 1, str(value or ''), text_format)
    summary.set_column('A:A', 42)
    summary.set_column('B:B', 28)
    utils.style_xlsxwriter_worksheet(workbook, summary, 4 + len(summary_rows), 1, autofit=False)

    wbs_sheet = workbook.add_worksheet('جزئیات WBS')
    wbs_headers = ['WBS / فعالیت', 'مقدار مصوب', 'انجام‌شده', 'فیزیکی (%)', 'برآورد فعال (ریال)',
                   'هزینه تحقق‌یافته (ریال)', 'پیشرفت مالی (%)', 'پرداخت (ریال)', 'برنامه']
    for column, heading in enumerate(wbs_headers):
        wbs_sheet.write_string(0, column, heading, header_format)
    for row_index, row in enumerate(context['rows'], start=1):
        label = f"{'　' * min(row.get('wbs_level', 0), 8)}{row.get('wbs_code') or ''} — {row.get('activity') or ''}"
        wbs_sheet.write_string(row_index, 0, label, text_format)
        wbs_sheet.write_number(row_index, 1, row.get('total_quantity') or 0, number_format)
        wbs_sheet.write_number(row_index, 2, row.get('executed_quantity') or 0, number_format)
        wbs_sheet.write_number(row_index, 3, row.get('physical_percent') or 0, percent_format)
        if row.get('estimate_amount') is not None:
            wbs_sheet.write_number(row_index, 4, row['estimate_amount'], money_format)
        else:
            wbs_sheet.write_blank(row_index, 4, None, money_format)
        wbs_sheet.write_number(row_index, 5, row.get('actual_cost') or 0, money_format)
        if row.get('financial_progress_percent') is not None:
            wbs_sheet.write_number(row_index, 6, row['financial_progress_percent'], percent_format)
        else:
            wbs_sheet.write_blank(row_index, 6, None, percent_format)
        wbs_sheet.write_number(row_index, 7, row.get('paid_cost') or 0, money_format)
        schedule = f"{row.get('planned_start_jalali') or '—'} تا {row.get('planned_end_jalali') or '—'}"
        wbs_sheet.write_string(row_index, 8, schedule, text_format)
    total_row = len(context['rows']) + 1
    wbs_sheet.write_string(total_row, 0, 'جمع هزینه‌های WBS', total_format)
    wbs_sheet.write_blank(total_row, 1, None, total_format)
    wbs_sheet.write_blank(total_row, 2, None, total_format)
    wbs_sheet.write_blank(total_row, 3, None, total_format)
    wbs_sheet.write_blank(total_row, 4, None, total_format)
    wbs_sheet.write_number(total_row, 5, context['wbs_actual_total'], total_format)
    wbs_sheet.write_blank(total_row, 6, None, total_format)
    wbs_sheet.write_number(total_row, 7, context['wbs_paid_total'], total_format)
    wbs_sheet.write_blank(total_row, 8, None, total_format)
    for column, width in enumerate([42, 18, 18, 16, 24, 26, 20, 22, 30]):
        wbs_sheet.set_column(column, column, width)
    utils.style_xlsxwriter_worksheet(workbook, wbs_sheet, total_row - 1, len(wbs_headers) - 1, autofit=False)

    activities = workbook.add_worksheet('فعالیت‌های بعدی')
    activity_headers = ['کد WBS', 'فعالیت', 'شروع برنامه', 'وضعیت', 'منابع برنامه', 'هزینهٔ پیش‌بینی منابع (ریال)']
    for column, heading in enumerate(activity_headers):
        activities.write_string(0, column, heading, header_format)
    status_labels = {'planned': 'برنامه‌ریزی‌شده', 'in_progress': 'در حال اجرا', 'blocked': 'متوقف'}
    for row_index, row in enumerate(context['next_rows'], start=1):
        resources = '، '.join(
            f"{item.get('resource_name')}: {item.get('quantity')} {item.get('unit') or ''}".strip()
            for item in row.get('resources', [])
        ) or 'ثبت نشده'
        activities.write_string(row_index, 0, str(row.get('wbs_code') or ''), text_format)
        activities.write_string(row_index, 1, str(row.get('activity') or ''), text_format)
        activities.write_string(row_index, 2, str(row.get('planned_start_jalali') or 'تعیین‌نشده'), text_format)
        activities.write_string(row_index, 3, status_labels.get(row.get('status'), str(row.get('status') or '')), text_format)
        activities.write_string(row_index, 4, resources, text_format)
        activities.write_number(row_index, 5, row.get('resource_estimate') or 0, money_format)
    for column, width in enumerate([16, 42, 20, 22, 60, 32]):
        activities.set_column(column, column, width)
    utils.style_xlsxwriter_worksheet(workbook, activities, len(context['next_rows']), len(activity_headers) - 1, autofit=False)

    workbook.close()
    output.seek(0)
    return output


def _xlsx_download_response(output, filename):
    """Return an XLSX response without WSGI file-wrapper/fileno assumptions."""
    return Response(
        output.getvalue(),
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'},
    )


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
                items = [dict(r) for r in conn.execute('SELECT ei.* FROM estimate_items ei WHERE ei.version_id=? ORDER BY ei.id', (selected['id'],)).fetchall()]
                for item in items:
                    item['quantity'] = _round_estimate_value(item['quantity'] or 0)
                    item['unit_price'] = _round_estimate_value(item['unit_price'] or 0)
                    item['estimated_amount'] = _round_estimate_value(item['quantity'] * item['unit_price'])
        finally:
            conn.close()
        return render_template('estimates.html', versions=versions, selected=selected, items=items)

    @app.route('/estimates/export/<int:version_id>')
    @auth.login_required
    def export_estimates(version_id):
        if not auth.has_permission('estimates.export'):
            return 'Access Denied', 403
        conn = utils.get_db_connection()
        try:
            version = conn.execute('SELECT version_no, title FROM estimate_versions WHERE id=?', (version_id,)).fetchone()
            if not version:
                flash('نسخهٔ برآورد پیدا نشد.', 'error')
                return redirect(url_for('estimates'))
            rows = conn.execute('''
                SELECT item_code,description,quantity,unit,unit_price,notes
                FROM estimate_items WHERE version_id=? ORDER BY id
            ''', (version_id,)).fetchall()
        finally:
            conn.close()

        import xlsxwriter
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})
        sheet = workbook.add_worksheet('اقلام برآورد')
        sheet.right_to_left()
        header_format = workbook.add_format({
            'bold': True, 'font_color': '#FFFFFF', 'bg_color': '#315A9B',
            'align': 'center', 'valign': 'vcenter', 'text_wrap': True, 'border': 1,
        })
        text_format = workbook.add_format({'text_wrap': True, 'valign': 'top'})
        quantity_format = workbook.add_format({'num_format': '0.00'})
        price_format = workbook.add_format({'num_format': '#,##0.00'})
        headers = ['کد ردیف', 'شرح', 'مقدار', 'واحد', 'قیمت واحد (ریال)', 'توضیحات']
        for column, header in enumerate(headers):
            sheet.write(0, column, header, header_format)
        for row_index, row in enumerate(rows, start=1):
            sheet.write(row_index, 0, row['item_code'] or '', text_format)
            sheet.write(row_index, 1, row['description'] or '', text_format)
            sheet.write_number(row_index, 2, _round_estimate_value(row['quantity'] or 0), quantity_format)
            sheet.write(row_index, 3, row['unit'] or '', text_format)
            sheet.write_number(row_index, 4, _round_estimate_value(row['unit_price'] or 0), price_format)
            sheet.write(row_index, 5, row['notes'] or '', text_format)
        for column, width in enumerate([18, 42, 18, 14, 24, 40]):
            sheet.set_column(column, column, width)
        sheet.freeze_panes(1, 0)
        if rows:
            sheet.autofilter(0, 0, len(rows), len(headers) - 1)
        workbook.close()
        output.seek(0)
        return _xlsx_download_response(output, f'estimate_{version_id}.xlsx')

    @app.route('/estimates/template')
    @auth.login_required
    def download_estimate_template():
        if not auth.has_permission('estimates.template'):
            return 'Access Denied', 403
        template_path = os.path.join(os.path.dirname(__file__), 'estimate_template.xlsx')
        return send_file(template_path, as_attachment=True, download_name='estimate_template.xlsx',
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    @app.route('/estimates/import', methods=['POST'])
    @auth.login_required
    def import_estimates():
        if not auth.has_permission('estimates.import'):
            return 'Access Denied', 403
        upload = request.files.get('estimate_file')
        version_id = request.form.get('version_id', type=int)
        if not upload or not upload.filename:
            flash('فایل Excel را انتخاب کنید.', 'error')
            return redirect(url_for('estimates', version_id=version_id))

        import openpyxl
        try:
            workbook = openpyxl.load_workbook(io.BytesIO(upload.read()), data_only=True, read_only=True)
            sheet = workbook['اقلام برآورد'] if 'اقلام برآورد' in workbook.sheetnames else workbook.active
            rows = sheet.iter_rows(values_only=True)
            headers = [str(value).strip() if value is not None else '' for value in next(rows, ())]
            columns = {name: index for index, name in enumerate(headers)}
            required_headers = {'کد ردیف', 'شرح', 'مقدار', 'واحد', 'قیمت واحد (ریال)'}
            missing_headers = required_headers - columns.keys()
            if missing_headers:
                raise ValueError('ستون‌های لازم در فایل نیست: ' + '، '.join(sorted(missing_headers)))

            conn = utils.get_db_connection()
            try:
                version = conn.execute('SELECT status FROM estimate_versions WHERE id=?', (version_id,)).fetchone()
                if not version or version['status'] != 'draft':
                    raise ValueError('ورود اطلاعات فقط به نسخهٔ پیش‌نویس انجام می‌شود.')

                conn.execute('BEGIN')
                count = 0
                for row_number, row in enumerate(rows, start=2):
                    if not row or not any(value is not None and str(value).strip() for value in row):
                        continue

                    def field(name, default=None):
                        index = columns.get(name)
                        return row[index] if index is not None and index < len(row) else default

                    def numeric(value, column_name):
                        if value is None or (isinstance(value, str) and not value.strip()):
                            raise ValueError(f'ستون «{column_name}» در ردیف {row_number} خالی است.')
                        if isinstance(value, (int, float)) and not isinstance(value, bool):
                            return float(value)
                        text = str(value).strip().translate(str.maketrans(
                            '۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789'
                        )).replace(',', '').replace('٬', '').replace('٫', '.')
                        try:
                            return float(text)
                        except ValueError:
                            raise ValueError(f'ستون «{column_name}» در ردیف {row_number} عدد معتبر نیست.')

                    item_code = str(field('کد ردیف', '') or '').strip()
                    description = str(field('شرح', '') or '').strip()
                    try:
                        quantity = _round_estimate_value(numeric(field('مقدار'), 'مقدار'))
                        unit_price = _round_estimate_value(numeric(field('قیمت واحد (ریال)'), 'قیمت واحد (ریال)'))
                    except (TypeError, ValueError) as error:
                        raise ValueError(str(error) or f'مقدار یا نرخ در ردیف {row_number} عدد معتبر نیست.')
                    unit = str(field('واحد', '') or '').strip()
                    if not math.isfinite(quantity) or not math.isfinite(unit_price):
                        raise ValueError(f'مقدار یا نرخ در ردیف {row_number} معتبر نیست.')
                    if not item_code or not description or not unit:
                        raise ValueError(f'کد ردیف، شرح و واحد در ردیف {row_number} الزامی است.')
                    if quantity < 0 or unit_price < 0:
                        raise ValueError(f'مقدار یا قیمت واحد در ردیف {row_number} نمی‌تواند منفی باشد.')
                    conn.execute('''
                        INSERT INTO estimate_items
                        (version_id,item_code,description,quantity,unit,unit_price,notes,created_at)
                        VALUES (?,?,?,?,?,?,?,?)
                    ''', (version_id, item_code, description, f'{quantity:.2f}', unit, f'{unit_price:.2f}',
                          str(field('توضیحات', '') or '').strip(),
                          datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
                    count += 1
                if not count:
                    raise ValueError('هیچ ردیف قابل ورود در فایل پیدا نشد.')
                conn.commit()
                flash(f'{count} ردیف برآورد وارد نسخهٔ پیش‌نویس شد.', 'success')
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
            workbook.close()
        except (ValueError, OSError, KeyError, openpyxl.utils.exceptions.InvalidFileException) as error:
            flash(str(error) or 'خواندن فایل Excel ممکن نشد.', 'error')
        except Exception:
            flash('ساختار فایل Excel قابل خواندن نیست؛ فایل نمونه را دریافت و طبق راهنما تکمیل کنید.', 'error')
        return redirect(url_for('estimates', version_id=version_id))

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

    @app.route('/estimates/versions/<int:version_id>/delete', methods=['POST'])
    @auth.login_required
    def delete_estimate_version(version_id):
        if not auth.has_permission('estimates.edit'):
            return 'Access Denied', 403
        conn = utils.get_db_connection()
        try:
            conn.execute('BEGIN IMMEDIATE')
            version = conn.execute('SELECT id,version_no,title,status FROM estimate_versions WHERE id=?', (version_id,)).fetchone()
            if not version:
                raise ValueError('نسخهٔ متره پیدا نشد.')
            linked_count = conn.execute('''
                SELECT COUNT(DISTINCT l.estimate_item_id)
                FROM secondary_contract_estimate_items l
                JOIN estimate_items ei ON ei.id=l.estimate_item_id
                WHERE ei.version_id=?
            ''', (version_id,)).fetchone()[0]
            if linked_count:
                raise ValueError(f'این نسخه {linked_count} قلم متصل به قرارداد تأمین دارد؛ ابتدا این اقلام را از قراردادهای مربوط حذف کنید.')
            conn.execute('DELETE FROM estimate_items WHERE version_id=?', (version_id,))
            conn.execute('DELETE FROM estimate_versions WHERE id=?', (version_id,))
            conn.commit()
            flash(f'نسخهٔ مترهٔ «{version["version_no"]} — {version["title"]}» و همهٔ ردیف‌های آن حذف شد.', 'success')
        except ValueError as error:
            conn.rollback()
            flash(str(error), 'error')
        except sqlite3.Error:
            conn.rollback()
            flash('حذف نسخهٔ متره انجام نشد؛ اطلاعات نسخه و قراردادهای مرتبط را بررسی کنید.', 'error')
        finally:
            conn.close()
        return redirect(url_for('estimates'))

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
            if not version or (version['status'] != 'draft' and not (item_id and version['status'] == 'active')):
                raise ValueError('افزودن ردیف فقط در پیش‌نویس ممکن است؛ ویرایش ردیف در نسخهٔ فعال یا پیش‌نویس انجام می‌شود.')
            item_code = request.form.get('item_code', '').strip()
            description = request.form.get('description', '').strip()
            quantity = _round_estimate_value(_number(request.form.get('quantity'), 0))
            unit = request.form.get('unit', '').strip()
            unit_price = _round_estimate_value(_number(request.form.get('unit_price'), 0))
            notes = request.form.get('notes', '').strip()
            if not item_code or not description or not unit or quantity < 0 or unit_price < 0:
                raise ValueError('کد ردیف، شرح و واحد را وارد کنید و مقدار و قیمت واحد را معتبر ثبت کنید.')
            values=(version_id,item_code,description,f'{quantity:.2f}',unit,f'{unit_price:.2f}',notes)
            if item_id:
                cur=conn.execute('''UPDATE estimate_items SET version_id=?,item_code=?,description=?,quantity=?,unit=?,unit_price=?,notes=? WHERE id=?''',(*values,item_id))
                if not cur.rowcount: raise ValueError('ردیف متره و برآورد پیدا نشد.')
            else:
                conn.execute('''INSERT INTO estimate_items (version_id,item_code,description,quantity,unit,unit_price,notes,created_at) VALUES (?,?,?,?,?,?,?,?)''',(*values,datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
            conn.commit(); flash('ردیف برآورد ذخیره شد.', 'success')
        except (ValueError, sqlite3.IntegrityError) as error:
            conn.rollback(); flash(str(error) if isinstance(error,ValueError) else 'ذخیرهٔ ردیف انجام نشد.', 'error')
        finally:
            conn.close()
        version_id = request.form.get('version_id', type=int)
        return redirect(url_for('estimates', version_id=version_id, focus_item=item_id or 'new') + '#estimate-item-' + str(item_id or 'new'))

    @app.route('/estimates/items/<int:item_id>/delete', methods=['POST'])
    @auth.login_required
    def delete_estimate_item(item_id):
        if not auth.has_permission('estimates.edit'):
            return 'Access Denied', 403
        conn=utils.get_db_connection()
        try:
            row=conn.execute('SELECT ei.version_id,ev.status FROM estimate_items ei JOIN estimate_versions ev ON ev.id=ei.version_id WHERE ei.id=?',(item_id,)).fetchone()
            if row and row['status']=='draft':
                linked = conn.execute('SELECT 1 FROM secondary_contract_estimate_items WHERE estimate_item_id=? LIMIT 1',(item_id,)).fetchone()
                if linked:
                    flash('این قلم به یک قرارداد تأمین متصل است؛ ابتدا آن را از قرارداد جدا کنید.','error')
                else:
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
        return redirect(url_for('project_management_reports'))

    @app.route('/executions/<int:record_id>/review',methods=['POST'])
    @auth.login_required
    def review_execution(record_id):
        return redirect(url_for('project_management_reports'))

    @app.route('/project_costs',methods=['GET','POST'])
    @auth.login_required
    def project_costs():
        return redirect(url_for('project_management_reports'))

    @app.route('/project_reports')
    @auth.login_required
    def project_management_reports():
        if not auth.has_permission('project_management_reports.view'): return 'Access Denied',403
        export_format = request.args.get('export')
        if export_format == 'xlsx' and not auth.has_permission('project_management_reports.export'):
            return 'Access Denied', 403
        conn=utils.get_db_connection()
        try:
            version=conn.execute("SELECT * FROM estimate_versions WHERE status='active' ORDER BY id DESC LIMIT 1").fetchone()
            exec_by={r['wbs_code']:dict(r) for r in conn.execute("SELECT wbs_code,SUM(quantity) qty,SUM(amount) earned FROM execution_records WHERE status='approved' AND wbs_code IS NOT NULL GROUP BY wbs_code").fetchall()}
            receipt_coverage_by={r['wbs_code']:r['coverage'] or 0 for r in conn.execute("SELECT wbs_code,SUM(MAX(0,COALESCE(wbs_coverage_percent,0))) coverage FROM petty_cash_wbs WHERE wbs_code IS NOT NULL AND wbs_code!='' GROUP BY wbs_code").fetchall()}
            financials=_financial_allocations(conn)
            cost_by=financials['by_wbs']
            rows=[dict(r) for r in conn.execute('''SELECT pw.*,ap.planned_start,ap.planned_end,ap.status plan_status,ap.notes plan_notes FROM project_wbs pw LEFT JOIN activity_plans ap ON ap.wbs_code=pw.wbs_code ORDER BY pw.sort_order,pw.id''').fetchall()]
            wbs_codes = {str(row['wbs_code']) for row in rows if row.get('wbs_code')}
            parent_codes = {code.rsplit('.', 1)[0] for code in wbs_codes if '.' in code}
            for row in rows:
                code = str(row.get('wbs_code') or '')
                row['wbs_level'] = code.count('.')
                row['has_children'] = code in parent_codes
            total_weight=sum((r['weight_percent'] or 0) for r in rows)
            physical=0; estimate_total=0; actual_total=0; paid_total=0; earned_total=0
            if version:
                estimate_total = conn.execute('SELECT COALESCE(SUM(quantity*unit_price),0) FROM estimate_items WHERE version_id=?', (version['id'],)).fetchone()[0]
            for row in rows:
                planned_qty=row['total_quantity'] or 0; execution=exec_by.get(row['wbs_code'],{})
                executed=execution.get('qty') or 0
                manual=row.get('manual_progress_percent')
                if row['wbs_code'] in receipt_coverage_by:
                    # رسیدهای مرتبط مرجع پیشرفت فیزیکی هستند؛ تغییر ارتباط یا
                    # پوشش رسید باید بلافاصله در گزارش منعکس شود.
                    ratio=min(100,max(0,receipt_coverage_by.get(row['wbs_code'],0)))
                elif manual is not None:
                    ratio=min(100,max(0,manual))
                elif row.get('plan_status')=='completed':
                    ratio=100
                else:
                    execution_ratio=min(100,executed*100/planned_qty) if planned_qty>0 else 0
                    ratio=execution_ratio
                row['executed_quantity']=executed; row['physical_percent']=ratio
                row['weighted_progress']=(row['weight_percent'] or 0)*ratio/100
                row['estimate_amount']=None
                financial=cost_by.get(row['wbs_code'],{'actual':0,'paid':0,'committed':0})
                row['actual_cost']=financial.get('actual') or 0; row['paid_cost']=financial.get('paid') or 0; row['committed_cost']=financial.get('committed') or 0
                row['earned_amount']=execution.get('earned') or 0
                row['financial_progress_percent']=None
                row['planned_start_jalali']=_to_jalali(row['planned_start']); row['planned_end_jalali']=_to_jalali(row['planned_end'])
                physical+=row['weighted_progress']; actual_total+=row['actual_cost']; paid_total+=row['paid_cost']; earned_total+=row['earned_amount']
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
        report_context = {
            'rows': rows, 'physical': physical, 'total_weight': total_weight,
            'estimate_total': estimate_total, 'actual_total': actual_total,
            'paid_total': paid_total, 'earned_total': earned_total,
            'earned_percent': earned_total * 100 / estimate_total if estimate_total > 0 else 0,
            'actual_cost_percent': actual_total * 100 / estimate_total if estimate_total > 0 else 0,
            'commitment_total': contract_total + manual_commit, 'next_rows': next_rows,
            'estimate_version': dict(version) if version else None,
            'unallocated_actual': unallocated_actual, 'unallocated_paid': unallocated_paid,
            'wbs_actual_total': wbs_actual_total, 'wbs_paid_total': wbs_paid_total,
            'overpaid_receipt_count': overpaid_receipt_count,
            'overpaid_receipt_amount': overpaid_receipt_amount,
            'non_wbs_actual': non_wbs_actual, 'remaining_debt_total': remaining_debt_total,
        }
        if export_format == 'xlsx':
            report_context['project_name'] = session.get('active_project_name', '')
            output = _project_report_excel(report_context)
            return _xlsx_download_response(output, 'project_report.xlsx')
        return render_template('project_management_reports.html', **report_context)
