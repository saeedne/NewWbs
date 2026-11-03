from flask import Flask, session, send_from_directory, abort
import os
import secrets
import utils
import auth
import petty_cash_routes
import daily_worker_routes
import main_routes
import project_wbs_routes
import business_routes
import delivery_routes

app = Flask(__name__)
app.secret_key = os.environ.get('FLASK_SECRET_KEY')
if not app.secret_key:
    secret_key_path = os.path.join(app.root_path, '.flask_secret_key')
    try:
        with open(secret_key_path, 'r', encoding='utf-8') as secret_file:
            app.secret_key = secret_file.read().strip()
    except FileNotFoundError:
        app.secret_key = secrets.token_hex(32)
        with open(secret_key_path, 'w', encoding='utf-8') as secret_file:
            secret_file.write(app.secret_key)
UPLOAD_FOLDER = os.path.join(app.root_path, 'static', 'uploads')
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER


@app.route('/sw.js')
def service_worker_file():
    """Serve the service worker from the site root so it can control all pages."""
    response = send_from_directory(app.static_folder, 'sw.js', mimetype='application/javascript')
    response.headers['Service-Worker-Allowed'] = '/'
    response.headers['Cache-Control'] = 'no-cache'
    return response

if not os.path.exists(UPLOAD_FOLDER):
    os.makedirs(UPLOAD_FOLDER)

# Initialize modules
utils.init_db()
utils.init_project_registry()
utils.init_registered_project_databases()
auth.init_auth_system(app)


@app.route('/project_uploads/<int:project_id>/<path:filename>')
@auth.login_required
def project_upload(project_id, filename):
    if session.get('active_project_id') != project_id:
        abort(404)
    return send_from_directory(utils.get_project_upload_folder(project_id), filename)


@app.route('/static/uploads/<path:filename>')
@auth.login_required
def legacy_project_upload(filename):
    # Legacy receipts for the original project were stored under Flask's static folder.
    if session.get('active_project_id') != 1:
        abort(404)
    return send_from_directory(UPLOAD_FOLDER, filename)

# Initialize all route files
petty_cash_routes.init_petty_cash_routes(app)
daily_worker_routes.init_daily_worker_routes(app)
main_routes.init_main_routes(app)
project_wbs_routes.init_project_wbs_routes(app)
business_routes.init_business_routes(app)
delivery_routes.init_delivery_routes(app)

if __name__ == '__main__':
    # VS Code's debugger can conflict with Werkzeug's auto-reloader on Windows.
    app.run(host='0.0.0.0', port=5000, debug=True, use_reloader=False)
