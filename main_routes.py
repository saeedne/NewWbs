from flask import render_template, request, redirect, url_for, jsonify, session, flash
from datetime import date
import utils
import auth
import jdatetime



def init_main_routes(app):
    @app.route('/')
    @auth.login_required
    def root_route():
        dashboard_data_permissions = (
            'petty_cash_reports.view', 'daily_worker_reports.view',
            'project_progress.view',
        )
        if (auth.has_permission('dashboard.view')
                and any(auth.has_permission(code) for code in dashboard_data_permissions)):
            return redirect(url_for('dashboard'))
        if auth.has_permission('admin_dashboard.view'):
            return redirect(url_for('admin_dashboard'))
        landing_pages = [
            ('roles.manage', 'roles'), ('petty_cash.view', 'petty_cash'),
            ('project_wbs.view', 'project_wbs'), ('project_progress.view', 'project_progress'),
            ('petty_cash_reports.view', 'petty_cash_reports'),
            ('daily_workers.view', 'daily_worker'),
            ('daily_worker_reports.view', 'daily_worker_reports'),
            ('parties.view', 'parties_directory'),
            ('contracts.view', 'project_contracts'),
            ('secondary_contracts.view', 'secondary_contracts'),
            ('estimates.view', 'estimates'),
            ('plans.view', 'activity_plans'),
            ('executions.view', 'executions'),
            ('project_costs.view', 'project_costs'),
            ('project_management_reports.view', 'project_management_reports'),
        ]
        for permission, endpoint in landing_pages:
            if auth.has_permission(permission):
                return redirect(url_for(endpoint))
        if auth.has_permission('dashboard.view'):
            return redirect(url_for('dashboard'))
        return redirect(url_for('parties_directory'))

    @app.route('/admin_dashboard')
    @auth.login_required
    def admin_dashboard():
        return render_template('admin_dashboard.html')

    @app.route('/dashboard')
    @auth.login_required
    def dashboard():
        if not auth.has_permission('dashboard.view'):
            flash('شما به این بخش دسترسی ندارید.', 'error')
            return redirect(url_for('admin_dashboard'))

        dashboard_sections = {
            'petty_cash': auth.has_permission('petty_cash_reports.view'),
            'daily_workers': auth.has_permission('daily_worker_reports.view'),
            'project_progress': auth.has_permission('project_progress.view'),
        }
        dashboard_actions = {
            'petty_cash': auth.has_permission('petty_cash.view'),
            'daily_workers': auth.has_permission('daily_workers.view'),
            'project_wbs': auth.has_permission('project_wbs.view'),
        }

        dashboard_summary = {
            'can_contract': auth.has_permission('contracts.view'),
            'can_project_report': auth.has_permission('project_management_reports.view'),
            'can_secondary_contracts': auth.has_permission('secondary_contracts.view'),
            'can_estimate': auth.has_permission('estimates.view'),
            'can_plans': auth.has_permission('plans.view'),
            'can_executions': auth.has_permission('executions.view'),
            'visible': True,
            'contract_count': 0, 'contract_amount': 0,
            'secondary_count': 0, 'secondary_amount': 0,
            'estimate_amount': 0, 'upcoming': [], 'recent_activities': [],
            'pending_execution_count': 0,
        }

        daily_workers = []
        conn = utils.get_db_connection()
        try:
            if dashboard_sections['daily_workers']:
                daily_workers = get_daily_worker_data(conn)

            if dashboard_summary['can_contract']:
                contract = conn.execute("SELECT COUNT(*) AS count, COALESCE(SUM(amount),0) AS amount FROM project_contracts WHERE status IN ('active','suspended')").fetchone()
                dashboard_summary['contract_count'] = contract['count']
                dashboard_summary['contract_amount'] = contract['amount']

            if dashboard_summary['can_secondary_contracts']:
                contracts = conn.execute("SELECT COUNT(*) AS count, COALESCE(SUM(amount),0) AS amount FROM secondary_contracts WHERE status IN ('active','suspended')").fetchone()
                dashboard_summary['secondary_count'] = contracts['count']
                dashboard_summary['secondary_amount'] = contracts['amount']

            if dashboard_summary['can_estimate']:
                dashboard_summary['estimate_amount'] = conn.execute("SELECT COALESCE(SUM(ei.quantity*(1+ei.waste_percent/100)*ei.unit_price),0) FROM estimate_items ei JOIN estimate_versions ev ON ev.id=ei.version_id WHERE ev.status='active'").fetchone()[0]

            if dashboard_summary['can_plans']:
                upcoming = conn.execute("SELECT pw.wbs_code, pw.activity, ap.planned_start, ap.status FROM activity_plans ap JOIN project_wbs pw ON pw.wbs_code=ap.wbs_code WHERE ap.status!='completed' ORDER BY CASE WHEN ap.planned_start IS NULL THEN 1 ELSE 0 END, ap.planned_start, pw.sort_order, pw.id LIMIT 5").fetchall()
                for item in upcoming:
                    row = dict(item)
                    if row['planned_start']:
                        try:
                            row['planned_start_jalali'] = jdatetime.date.fromgregorian(date=date.fromisoformat(row['planned_start'][:10])).strftime('%Y/%m/%d')
                        except (TypeError, ValueError):
                            row['planned_start_jalali'] = row['planned_start']
                    else:
                        row['planned_start_jalali'] = '—'
                    dashboard_summary['upcoming'].append(row)

                recent = conn.execute("""SELECT pw.wbs_code,pw.activity,ap.status,ap.updated_at,ap.planned_start,ap.planned_end
                    FROM activity_plans ap JOIN project_wbs pw ON pw.wbs_code=ap.wbs_code
                    WHERE ap.status IN ('completed','in_progress') AND instr(pw.wbs_code,'.')>0
                    ORDER BY COALESCE(ap.updated_at,'') DESC, COALESCE(ap.planned_end,ap.planned_start,'') DESC, pw.sort_order DESC, pw.id DESC
                    LIMIT 3""").fetchall()
                status_labels = {'completed':'تکمیل‌شده','in_progress':'در حال اجرا'}
                for item in recent:
                    row = dict(item)
                    row['status_label'] = status_labels.get(row['status'], row['status'])
                    date_value = (row.get('updated_at') or '')[:10] or row.get('planned_end') or row.get('planned_start')
                    try:
                        row['updated_at_jalali'] = jdatetime.date.fromgregorian(date=date.fromisoformat(date_value[:10])).strftime('%Y/%m/%d') if date_value else '—'
                    except (TypeError, ValueError):
                        row['updated_at_jalali'] = date_value or '—'
                    dashboard_summary['recent_activities'].append(row)

            if dashboard_summary['can_executions']:
                dashboard_summary['pending_execution_count'] = conn.execute("SELECT COUNT(*) FROM execution_records WHERE status='reported'").fetchone()[0]
        finally:
            conn.close()

        return render_template(
            'dashboard.html',
            dashboard_sections=dashboard_sections,
            dashboard_actions=dashboard_actions,
            dashboard_summary=dashboard_summary,
            daily_workers=daily_workers
        )

    @app.route('/api/petty_cash_by_date_range')
    @auth.login_required
    def petty_cash_by_date_range():
        if not auth.has_permission('petty_cash_reports.view'):
            return jsonify({'error': 'Access Denied'}), 403
        start_date = request.args.get('start_date')
        end_date = request.args.get('end_date')
        if not start_date or not end_date:
            return jsonify({'labels': [], 'amounts': []})

        conn = utils.get_db_connection()
        try:
            start = utils.shamsi_to_miladi(start_date).strftime('%Y-%m-%d 00:00:00')
            end = utils.shamsi_to_miladi(end_date).strftime('%Y-%m-%d 23:59:59')
            records = conn.execute('''
                SELECT date, SUM(total_amount) AS total_amount
                FROM petty_cash
                WHERE timestamp BETWEEN ? AND ?
                GROUP BY date ORDER BY date
            ''', (start, end)).fetchall()
        finally:
            conn.close()
        return jsonify({
            'labels': [record['date'] for record in records],
            'amounts': [record['total_amount'] for record in records]
        })

    @app.route('/api/petty_cash_by_date')
    @auth.login_required
    def petty_cash_by_date():
        if not auth.has_permission('petty_cash_reports.view'):
            return jsonify({'error': 'Access Denied'}), 403
        start_date = request.args.get('start_date')
        end_date = request.args.get('end_date')
        if not start_date or not end_date:
            return jsonify({'records': []})

        conn = utils.get_db_connection()
        try:
            start = utils.shamsi_to_miladi(start_date).strftime('%Y-%m-%d 00:00:00')
            end = utils.shamsi_to_miladi(end_date).strftime('%Y-%m-%d 23:59:59')
            records = conn.execute(
                'SELECT * FROM petty_cash WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp DESC',
                (start, end)
            ).fetchall()
        finally:
            conn.close()
        return jsonify({'records': [dict(record) for record in records]})

    @app.route('/api/petty_cash_chart_data')
    @auth.login_required
    def petty_cash_chart_data():
        if not auth.has_permission('petty_cash_reports.view'):
            return jsonify({'error': 'Access Denied'}), 403
        conn = utils.get_db_connection()
        try:
            records = conn.execute('''
                SELECT STRFTIME('%Y-%m', timestamp) AS month,
                       SUM(total_amount) AS total_amount
                FROM petty_cash
                GROUP BY month ORDER BY month DESC LIMIT 12
            ''').fetchall()
        finally:
            conn.close()

        records = list(reversed(records))
        labels = []
        for record in records:
            year, month = record['month'].split('-')
            labels.append(
                jdatetime.date.fromgregorian(
                    year=int(year), month=int(month), day=1
                ).strftime('%B %Y')
            )
        return jsonify({'labels': labels, 'amounts': [record['total_amount'] for record in records]})

    @app.route('/api/daily_workers_by_date_range')
    @auth.login_required
    def daily_workers_by_date_range():
        if not auth.has_permission('daily_worker_reports.view'):
            return jsonify({'error': 'Access Denied'}), 403
        start_date = request.args.get('start_date')
        end_date = request.args.get('end_date')
        if not start_date or not end_date:
            return jsonify({'records': []})

        conn = utils.get_db_connection()
        try:
            start = utils.shamsi_to_miladi(start_date).strftime('%Y-%m-%d 00:00:00')
            end = utils.shamsi_to_miladi(end_date).strftime('%Y-%m-%d 23:59:59')
            records = conn.execute(
                'SELECT * FROM daily_workers WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp DESC',
                (start, end)
            ).fetchall()
        finally:
            conn.close()
        return jsonify({'records': [dict(record) for record in records]})




def get_daily_worker_data(conn):
    today = date.today().isoformat()
    return conn.execute('''
        SELECT foreman_name, worker_count, location
        FROM daily_workers WHERE timestamp LIKE ?
    ''', (f'{today}%',)).fetchall()
