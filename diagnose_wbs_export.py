import importlib.metadata
import inspect
import os
import sys
import traceback


project = "/home/cp63927264387/wbs_app"
log_path = os.path.join(project, "wbs_export_diagnostic.log")
lines = [f"Python executable: {sys.executable}", f"Python version: {sys.version}"]

try:
    import flask
    from flask import send_file

    lines.append(f"Flask version: {importlib.metadata.version('Flask')}")
    send_file_parameters = inspect.signature(send_file).parameters
    lines.append(
        "Flask send_file supports download_name: "
        + str("download_name" in send_file_parameters)
    )
except Exception:
    lines.append("Flask check failed:\n" + traceback.format_exc())

try:
    import openpyxl

    lines.append(f"openpyxl version: {openpyxl.__version__}")
except Exception:
    lines.append("openpyxl import failed:\n" + traceback.format_exc())

try:
    sys.path.insert(0, project)
    import utils
    import project_wbs_routes
    from flask import send_file

    conn = utils.get_db_connection()
    try:
        row = conn.execute("SELECT COUNT(*) FROM project_wbs").fetchone()
        lines.append(f"WBS row count in default project database: {row[0]}")
        output = project_wbs_routes._create_current_wbs_export(conn)
        lines.append(f"Workbook generation succeeded; bytes: {output.getbuffer().nbytes}")

        try:
            response = send_file(
                output,
                as_attachment=True,
                download_name="WBS_فعلی_پروژه.xlsx",
                mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            lines.append(f"Flask send_file succeeded; status: {response.status_code}")
        except Exception:
            lines.append("Flask send_file failed:\n" + traceback.format_exc())
    finally:
        conn.close()
except Exception:
    lines.append("WBS export generation failed:\n" + traceback.format_exc())

with open(log_path, "w", encoding="utf-8") as log:
    log.write("\n\n".join(lines))
