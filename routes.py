from flask import Flask, render_template, request, redirect, url_for, jsonify, Response, session, flash
import sqlite3
from datetime import datetime, date
import os
import csv
import io
import jdatetime
import urllib.parse
import zipfile
import json
import utils
import uuid
import auth

def init_routes(app):
















        






    @app.route('/petty_cash')
    @auth.login_required
    def petty_cash():
        if not auth.has_permission('petty_cash'):
            flash("شما به این بخش دسترسی ندارید.", "error")
            return redirect(url_for('admin_dashboard'))
        
        conn = utils.get_db_connection()
        try:
            records = conn.execute('''
                SELECT * FROM petty_cash ORDER BY timestamp DESC
            ''').fetchall()
            users = conn.execute("SELECT username, name, role FROM users ORDER BY name").fetchall()
        finally:
            conn.close()
        
        return render_template('petty_cash.html', records=records, users=users)

    @app.route('/add_petty_cash', methods=['POST'])
    @auth.login_required
    def add_petty_cash():
        if not auth.has_permission('petty_cash'):
            flash("شما به این بخش دسترسی ندارید.", "error")
            return redirect(url_for('petty_cash'))

        try:
            date_fa = request.form['date_fa']
            description = request.form['description']
            unit = request.form['unit']
            amount = request.form['amount']
            unit_price = request.form['unit_price']
            discount = request.form['discount']
            total_amount = request.form['total_amount']
            location = request.form['location']
            notes = request.form['notes']
            source = request.form['source']
            invoice_number = request.form['invoice_number']
            settlement_status = request.form['settlement_status']
            payer = request.form['payer']
            
            receipt_image = request.files.get('receipt_image')
            image_path = None
            if receipt_image and receipt_image.filename != '':
                if not os.path.exists(utils.UPLOAD_FOLDER):
                    os.makedirs(utils.UPLOAD_FOLDER)
                
                filename = str(uuid.uuid4()) + os.path.splitext(receipt_image.filename)[1]
                filepath = os.path.join(utils.UPLOAD_FOLDER, filename)
                
                with open(filepath, 'wb') as f:
                    f.write(receipt_image.read())
                
                image_path = '/static/uploads/' + filename
            
            shamsi_dt = jdatetime.datetime.strptime(f'{date_fa}', '%Y/%m/%d')
            miladi_dt = shamsi_dt.togregorian()
            timestamp = miladi_dt.strftime('%Y-%m-%d %H:%M:%S')

            conn = utils.get_db_connection()
            conn.execute('''
                INSERT INTO petty_cash (date, description, unit, amount, unit_price, discount, total_amount, location, notes, source, invoice_number, settlement_status, payer, receipt_image_path, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (date_fa, description, unit, amount, unit_price, discount, total_amount, location, notes, source, invoice_number, settlement_status, payer, image_path, timestamp))
            conn.commit()
            
            flash("ثبت تنخواه با موفقیت انجام شد.", "success")
            utils.log_action(session['user']['username'], 'ثبت تنخواه جدید', f'شرح: {description}, مبلغ کل: {total_amount}')
        except Exception as e:
            flash(f"خطا در ثبت تنخواه: {e}", "error")
            print(f"Error adding petty cash: {e}")
        finally:
            conn.close()
        
        return redirect(url_for('petty_cash'))

    @app.route('/autocomplete/petty_cash_field/<field_name>')
    @auth.login_required
    def autocomplete_petty_cash_field(field_name):
        conn = utils.get_db_connection()
        try:
            if field_name in ['description', 'unit', 'location', 'source']:
                distinct_values = conn.execute(f"SELECT DISTINCT {field_name} FROM petty_cash WHERE {field_name} IS NOT NULL AND {field_name} != ''").fetchall()
                return jsonify([row[0] for row in distinct_values])
        finally:
            conn.close()
        return jsonify([])

    @app.route('/autocomplete/daily_worker_field/<field_name>')
    @auth.login_required
    def autocomplete_daily_worker_field(field_name):
        conn = utils.get_db_connection()
        try:
            if field_name in ['foreman_name', 'location']:
                distinct_values = conn.execute(f"SELECT DISTINCT {field_name} FROM daily_workers WHERE {field_name} IS NOT NULL AND {field_name} != ''").fetchall()
                return jsonify([row[0] for row in distinct_values])
        finally:
            conn.close()
        return jsonify([])

    @app.route('/get_users_for_dropdown')
    @auth.login_required
    def get_users_for_dropdown():
        conn = utils.get_db_connection()
        try:
            users = conn.execute("SELECT name FROM users ORDER BY name").fetchall()
            return jsonify([user['name'] for user in users])
        finally:
            conn.close()

    @app.route('/petty_cash_reports')
    @auth.login_required
    def petty_cash_reports():
        if not auth.has_permission('petty_cash_reports'):
            flash("شما به این بخش دسترسی ندارید.", "error")
            return redirect(url_for('admin_dashboard'))

        conn = utils.get_db_connection()
        
        start_date_fa = request.args.get('start_date')
        end_date_fa = request.args.get('end_date')
        payer_filter = request.args.get('payer_filter')
        settlement_status_filter = request.args.get('settlement_status_filter')

        query = '''
            SELECT * FROM petty_cash
        '''
        params = []
        conditions = []
        
        if start_date_fa:
            try:
                g_date = utils.shamsi_to_miladi(start_date_fa)
                conditions.append('timestamp >= ?')
                params.append(g_date.strftime('%Y-%m-%d 00:00:00'))
            except (ValueError, IndexError):
                pass
                
        if end_date_fa:
            try:
                g_date = utils.shamsi_to_miladi(end_date_fa)
                conditions.append('timestamp <= ?')
                params.append(g_date.strftime('%Y-%m-%d 23:59:59'))
            except (ValueError, IndexError):
                pass
                
        if payer_filter and payer_filter != 'all':
            conditions.append('payer = ?')
            params.append(payer_filter)

        if settlement_status_filter and settlement_status_filter != 'all':
            conditions.append('settlement_status = ?')
            params.append(settlement_status_filter)

        if conditions:
            query += ' WHERE ' + ' AND '.join(conditions)

        query += ' ORDER BY timestamp DESC'
        
        try:
            records = conn.execute(query, params).fetchall()
            payers = conn.execute("SELECT DISTINCT payer FROM petty_cash").fetchall()
            settlement_statuses = conn.execute("SELECT DISTINCT settlement_status FROM petty_cash").fetchall()
        finally:
            conn.close()

        utils.log_action(session['user']['username'], 'مشاهده گزارش تنخواه')
        return render_template('petty_cash_reports.html', 
                               records=records,
                               payers=[p['payer'] for p in payers],
                               settlement_statuses=[s['settlement_status'] for s in settlement_statuses],
                               start_date=start_date_fa,
                               end_date=end_date_fa,
                               selected_payer=payer_filter,
                               selected_status=settlement_status_filter)

    @app.route('/export/petty_cash_reports')
    @auth.login_required
    def export_petty_cash_reports():
        if not auth.has_permission('petty_cash_reports'):
            return "Access Denied", 403
        
        start_date_fa = request.args.get('start_date')
        end_date_fa = request.args.get('end_date')
        payer_filter = request.args.get('payer_filter')
        settlement_status_filter = request.args.get('settlement_status_filter')
        
        query = '''
            SELECT * FROM petty_cash
        '''
        params = []
        conditions = []
        
        if start_date_fa:
            try:
                g_date = utils.shamsi_to_miladi(start_date_fa)
                conditions.append('timestamp >= ?')
                params.append(g_date.strftime('%Y-%m-%d 00:00:00'))
            except (ValueError, IndexError):
                pass
        
        if end_date_fa:
            try:
                g_date = utils.shamsi_to_miladi(end_date_fa)
                conditions.append('timestamp <= ?')
                params.append(g_date.strftime('%Y-%m-%d 23:59:59'))
            except (ValueError, IndexError):
                pass
                
        if payer_filter and payer_filter != 'all':
            conditions.append('payer = ?')
            params.append(payer_filter)
            
        if settlement_status_filter and settlement_status_filter != 'all':
            conditions.append('settlement_status = ?')
            params.append(settlement_status_filter)
            
        if conditions:
            query += ' WHERE ' + ' AND '.join(conditions)
        
        query += ' ORDER BY timestamp DESC'
        
        conn = utils.get_db_connection()
        try:
            records = conn.execute(query, params).fetchall()
        finally:
            conn.close()
            
        si = io.StringIO()
        writer = csv.writer(si, dialect='excel')
        headers = ['شناسه', 'تاریخ', 'شرح', 'واحد', 'مقدار', 'فی', 'تخفیف', 'مبلغ کل', 'محل استفاده', 'توضیحات', 'محل تامین', 'شماره فاکتور', 'وضعیت تسویه', 'پرداخت کننده']
        writer.writerow(headers)
        
        for record in records:
            writer.writerow([
                record['id'],
                record['date'],
                record['description'],
                record['unit'],
                record['amount'],
                record['unit_price'],
                record['discount'],
                record['total_amount'],
                record['location'],
                record['notes'],
                record['source'],
                record['invoice_number'],
                record['settlement_status'],
                record['payer']
            ])
            
        output = si.getvalue().encode('utf-8-sig') 
        response = Response(output, mimetype='text/csv')
        response.headers['Content-Disposition'] = 'attachment; filename=petty_cash_reports.csv'
        
        utils.log_action(session['user']['username'], 'خروجی گرفتن از گزارش تنخواه')
        return response

    @app.route('/edit_petty_cash/<int:record_id>', methods=['POST'])
    @auth.login_required
    def edit_petty_cash(record_id):
        if not auth.has_permission('petty_cash_reports'):
            flash("شما به این بخش دسترسی ندارید.", "error")
            return redirect(url_for('petty_cash_reports'))

        date_fa = request.form['date_fa']
        description = request.form['description']
        unit = request.form['unit']
        amount = request.form['amount'].replace(',', '')  # Remove commas
        unit_price = request.form['unit_price'].replace(',', '') # Remove commas
        discount = request.form['discount'].replace(',', '') # Remove commas
        total_amount = request.form['total_amount'].replace(',', '') # Remove commas
        location = request.form['location']
        notes = request.form['notes']
        source = request.form['source']
        invoice_number = request.form['invoice_number']
        settlement_status = request.form['settlement_status']
        payer = request.form['payer']
        
        try:
            shamsi_dt = jdatetime.datetime.strptime(f'{date_fa}', '%Y/%m/%d')
            miladi_dt = shamsi_dt.togregorian()
            timestamp = miladi_dt.strftime('%Y-%m-%d %H:%M:%S')
        except ValueError:
            flash("فرمت تاریخ نامعتبر است.", "error")
            return redirect(url_for('petty_cash_reports'))

        conn = utils.get_db_connection()
        try:
            conn.execute('''
                UPDATE petty_cash
                SET date = ?, description = ?, unit = ?, amount = ?, unit_price = ?, discount = ?, total_amount = ?, location = ?, notes = ?, source = ?, invoice_number = ?, settlement_status = ?, payer = ?, timestamp = ?
                WHERE id = ?
            ''', (date_fa, description, unit, amount, unit_price, discount, total_amount, location, notes, source, invoice_number, settlement_status, payer, timestamp, record_id))
            conn.commit()
            flash("رکورد تنخواه با موفقیت ویرایش شد.", "success")
            utils.log_action(session['user']['username'], 'ویرایش رکورد تنخواه', f'رکورد با شناسه {record_id} ویرایش شد.')
        except Exception as e:
            flash(f"خطایی در ویرایش رکورد تنخواه رخ داد: {e}", "error")
            print(f"Error editing petty cash: {e}")
        finally:
            conn.close()
        return redirect(url_for('petty_cash_reports'))

    @app.route('/delete_petty_cash/<int:record_id>', methods=['POST'])
    @auth.login_required
    def delete_petty_cash(record_id):
        if not auth.has_permission('petty_cash_reports'):
            flash("شما به این بخش دسترسی ندارید.", "error")
            return redirect(url_for('petty_cash_reports'))

        conn = utils.get_db_connection()
        try:
            conn.execute('DELETE FROM petty_cash WHERE id = ?', (record_id,))
            conn.commit()
            flash("رکورد تنخواه با موفقیت حذف شد.", "success")
            utils.log_action(session['user']['username'], 'حذف رکورد تنخواه', f'رکورد با شناسه {record_id} حذف شد.')
        except Exception as e:
            flash(f"خطایی در حذف رکورد تنخواه رخ داد: {e}", "error")
            print(f"Error deleting petty cash: {e}")
        finally:
            conn.close()
        return redirect(url_for('petty_cash_reports'))

    @app.route('/daily_worker')
    @auth.login_required
    def daily_worker():
        if not auth.has_permission('daily_worker'):
            flash("شما به این بخش دسترسی ندارید.", "error")
            return redirect(url_for('admin_dashboard'))
        return render_template('daily_worker.html')

    @app.route('/add_daily_worker', methods=['POST'])
    @auth.login_required
    def add_daily_worker():
        if not auth.has_permission('daily_worker'):
            flash("شما به این بخش دسترسی ندارید.", "error")
            return redirect(url_for('daily_worker'))
        
        try:
            date_fa = request.form['date_fa']
            foreman_name = request.form['foreman_name']
            worker_count = int(request.form['worker_count'])
            daily_wage = request.form['daily_wage'].replace(',', '')
            transport_cost = int(request.form['transport_cost'].replace(',', ''))
            total_amount = int(request.form['total_amount'].replace(',', ''))
            location = request.form['location']
            
            # Check for negative daily wage
            try:
                daily_wage_int = int(daily_wage)
                if daily_wage_int < 0:
                    daily_wage = f'واریزی با فیش شماره {daily_wage_int * -1}'
                else:
                    daily_wage = daily_wage_int
            except ValueError:
                # If daily_wage is already a string (e.g., "واریزی با فیش شماره...")
                pass
            
            shamsi_dt = jdatetime.datetime.strptime(f'{date_fa}', '%Y/%m/%d')
            miladi_dt = shamsi_dt.togregorian()
            timestamp = miladi_dt.strftime('%Y-%m-%d %H:%M:%S')

            conn = utils.get_db_connection()
            conn.execute('''
                INSERT INTO daily_workers (date, foreman_name, worker_count, daily_wage, transport_cost, total_amount, location, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (date_fa, foreman_name, worker_count, daily_wage, transport_cost, total_amount, location, timestamp))
            conn.commit()
            
            flash("ثبت کارگر روزمزد با موفقیت انجام شد.", "success")
            utils.log_action(session['user']['username'], 'ثبت کارگر روزمزد', f'سرکارگر: {foreman_name}, مبلغ کل: {total_amount}')
        except Exception as e:
            flash(f"خطا در ثبت کارگر روزمزد: {e}", "error")
            print(f"Error adding daily worker: {e}")
        finally:
            conn.close()
        
        return redirect(url_for('daily_worker'))

    @app.route('/daily_worker_reports')
    @auth.login_required
    def daily_worker_reports():
        if not auth.has_permission('daily_worker_reports'):
            flash("شما به این بخش دسترسی ندارید.", "error")
            return redirect(url_for('admin_dashboard'))

        conn = utils.get_db_connection()
        
        start_date_fa = request.args.get('start_date')
        end_date_fa = request.args.get('end_date')
        foreman_filter = request.args.get('foreman_filter')

        query = '''
            SELECT * FROM daily_workers
        '''
        params = []
        conditions = []
        
        if start_date_fa:
            try:
                g_date = utils.shamsi_to_miladi(start_date_fa)
                conditions.append('timestamp >= ?')
                params.append(g_date.strftime('%Y-%m-%d 00:00:00'))
            except (ValueError, IndexError):
                pass
                
        if end_date_fa:
            try:
                g_date = utils.shamsi_to_miladi(end_date_fa)
                conditions.append('timestamp <= ?')
                params.append(g_date.strftime('%Y-%m-%d 23:59:59'))
            except (ValueError, IndexError):
                pass
                
        if foreman_filter and foreman_filter != 'all':
            conditions.append('foreman_name = ?')
            params.append(foreman_filter)

        if conditions:
            query += ' WHERE ' + ' AND '.join(conditions)

        query += ' ORDER BY timestamp DESC'
        
        try:
            records = conn.execute(query, params).fetchall()
            foremen = conn.execute("SELECT DISTINCT foreman_name FROM daily_workers").fetchall()
        finally:
            conn.close()

        utils.log_action(session['user']['username'], 'مشاهده گزارش کارگران روزمزد')
        return render_template('daily_worker_reports.html', 
                               records=records,
                               foremen=[f['foreman_name'] for f in foremen],
                               start_date=start_date_fa,
                               end_date=end_date_fa,
                               selected_foreman=foreman_filter)

    @app.route('/export_daily_worker_reports')
    @auth.login_required
    def export_daily_worker_reports():
        if not auth.has_permission('daily_worker_reports'):
            return "Access Denied", 403
        
        start_date_fa = request.args.get('start_date')
        end_date_fa = request.args.get('end_date')
        foreman_filter = request.args.get('foreman_filter')
        
        query = '''
            SELECT * FROM daily_workers
        '''
        params = []
        conditions = []
        
        if start_date_fa:
            try:
                g_date = utils.shamsi_to_miladi(start_date_fa)
                conditions.append('timestamp >= ?')
                params.append(g_date.strftime('%Y-%m-%d 00:00:00'))
            except (ValueError, IndexError):
                pass
        
        if end_date_fa:
            try:
                g_date = utils.shamsi_to_miladi(end_date_fa)
                conditions.append('timestamp <= ?')
                params.append(g_date.strftime('%Y-%m-%d 23:59:59'))
            except (ValueError, IndexError):
                pass
                
        if foreman_filter and foreman_filter != 'all':
            conditions.append('foreman_name = ?')
            params.append(foreman_filter)
            
        if conditions:
            query += ' WHERE ' + ' AND '.join(conditions)
        
        query += ' ORDER BY timestamp DESC'
        
        conn = utils.get_db_connection()
        try:
            records = conn.execute(query, params).fetchall()
        finally:
            conn.close()
            
        si = io.StringIO()
        writer = csv.writer(si, dialect='excel')
        headers = ['شناسه', 'تاریخ', 'سرکارگر', 'تعداد نفرات', 'مزد روزانه', 'هزینه ایاب و ذهاب', 'مبلغ کل روز', 'محل انجام کار']
        writer.writerow(headers)
        
        for record in records:
            writer.writerow([
                record['id'],
                record['date'],
                record['foreman_name'],
                record['worker_count'],
                record['daily_wage'],
                record['transport_cost'],
                record['total_amount'],
                record['location']
            ])
            
        output = si.getvalue().encode('utf-8-sig') 
        response = Response(output, mimetype='text/csv')
        response.headers['Content-Disposition'] = 'attachment; filename=daily_worker_reports.csv'
        
        utils.log_action(session['user']['username'], 'خروجی گرفتن از گزارش کارگران روزمزد')
        return response

    @app.route('/edit_daily_worker/<int:record_id>', methods=['POST'])
    @auth.login_required
    def edit_daily_worker(record_id):
        if not auth.has_permission('daily_worker_reports'):
            flash("شما به این بخش دسترسی ندارید.", "error")
            return redirect(url_for('daily_worker_reports'))

        date_fa = request.form['date_fa']
        foreman_name = request.form['foreman_name']
        worker_count = int(request.form['worker_count'])
        daily_wage = request.form['daily_wage'].replace(',', '')
        transport_cost = int(request.form['transport_cost'].replace(',', ''))
        total_amount = int(request.form['total_amount'].replace(',', ''))
        location = request.form['location']
        
        try:
            shamsi_dt = jdatetime.datetime.strptime(f'{date_fa}', '%Y/%m/%d')
            miladi_dt = shamsi_dt.togregorian()
            timestamp = miladi_dt.strftime('%Y-%m-%d %H:%M:%S')
        except ValueError:
            flash("فرمت تاریخ نامعتبر است.", "error")
            return redirect(url_for('daily_worker_reports'))

        conn = utils.get_db_connection()
        try:
            conn.execute('''
                UPDATE daily_workers
                SET date = ?, foreman_name = ?, worker_count = ?, daily_wage = ?, transport_cost = ?, total_amount = ?, location = ?, timestamp = ?
                WHERE id = ?
            ''', (date_fa, foreman_name, worker_count, daily_wage, transport_cost, total_amount, location, timestamp, record_id))
            conn.commit()
            flash("رکورد با موفقیت ویرایش شد.", "success")
            utils.log_action(session['user']['username'], 'ویرایش رکورد کارگر روزمزد', f'رکورد با شناسه {record_id} ویرایش شد.')
        except Exception as e:
            flash(f"خطایی در ویرایش رکورد رخ داد: {e}", "error")
            print(f"Error editing daily worker: {e}")
        finally:
            conn.close()
        return redirect(url_for('daily_worker_reports'))

    @app.route('/delete_daily_worker/<int:record_id>', methods=['POST'])
    @auth.login_required
    def delete_daily_worker(record_id):
        if not auth.has_permission('daily_worker_reports'):
            flash("شما به این بخش دسترسی ندارند.", "error")
            return redirect(url_for('daily_worker_reports'))

        conn = utils.get_db_connection()
        try:
            conn.execute('DELETE FROM daily_workers WHERE id = ?', (record_id,))
            conn.commit()
            flash("رکورد با موفقیت حذف شد.", "success")
            utils.log_action(session['user']['username'], 'حذف رکورد کارگر روزمزد', f'رکورد با شناسه {record_id} حذف شد.')
        except Exception as e:
            flash(f"خطایی در حذف رکورد رخ داد: {e}", "error")
            print(f"Error deleting daily worker: {e}")
        finally:
            conn.close()
        return redirect(url_for('daily_worker_reports'))

    @app.route('/admin_dashboard')
    @auth.login_required
    def admin_dashboard():
        if not auth.has_permission('admin_dashboard.view'):
            flash("شما به این بخش دسترسی ندارید.", "error")
            return redirect(url_for('index'))
        return render_template('admin_dashboard.html')






    @app.route('/api/petty_cash_by_date_range')
    @auth.login_required
    def petty_cash_by_date_range():
        start_date_fa = request.args.get('start_date')
        end_date_fa = request.args.get('end_date')
        
        if not start_date_fa or not end_date_fa:
            return jsonify({'records': []})

        conn = utils.get_db_connection()
        try:
            start_gregorian = utils.shamsi_to_miladi(start_date_fa).strftime('%Y-%m-%d 00:00:00')
            end_gregorian = utils.shamsi_to_miladi(end_date_fa).strftime('%Y-%m-%d 23:59:59')
            
            # Aggregate data by date
            records = conn.execute(
                'SELECT date, SUM(total_amount) AS total_amount FROM petty_cash WHERE timestamp BETWEEN ? AND ? GROUP BY date ORDER BY date', 
                (start_gregorian, end_gregorian)
            ).fetchall()
            
            # Prepare data for chart.js
            labels = [record['date'] for record in records]
            amounts = [record['total_amount'] for record in records]
            
            return jsonify({
                'labels': labels,
                'amounts': amounts
            })
        finally:
            conn.close()

    @app.route('/api/petty_cash_by_date')
    @auth.login_required
    def petty_cash_by_date():
        start_date_fa = request.args.get('start_date')
        end_date_fa = request.args.get('end_date')
        
        if not start_date_fa or not end_date_fa:
            return jsonify({'records': []})

        conn = utils.get_db_connection()
        try:
            start_gregorian = utils.shamsi_to_miladi(start_date_fa).strftime('%Y-%m-%d 00:00:00')
            end_gregorian = utils.shamsi_to_miladi(end_date_fa).strftime('%Y-%m-%d 23:59:59')
            
            records = conn.execute(
                'SELECT * FROM petty_cash WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp DESC', 
                (start_gregorian, end_gregorian)
            ).fetchall()
        finally:
            conn.close()
        
        return jsonify({'records': [dict(r) for r in records]})


    @app.route('/api/petty_cash_chart_data')
    @auth.login_required
    def petty_cash_chart_data():
        conn = utils.get_db_connection()
        
        # Fetch data for the last 12 months
        query = 'SELECT STRFTIME(\'%Y-%m\', timestamp) as month, SUM(total_amount) as total_amount FROM petty_cash GROUP BY month ORDER BY month DESC LIMIT 12'
        
        records = conn.execute(query).fetchall()
        conn.close()

        months_en = [record['month'] for record in records]
        amounts = [record['total_amount'] for record in records]
        
        # Reverse to show in chronological order
        months_en.reverse()
        amounts.reverse()

        # Convert month names to Persian
        months_fa = []
        for month_en in months_en:
            year, month = month_en.split('-')
            jalali_date = jdatetime.date.fromgregorian(year=int(year), month=int(month), day=1)
            months_fa.append(jalali_date.strftime('%B %Y'))

        return jsonify({
            'labels': months_fa,
            'amounts': amounts
        })
    

