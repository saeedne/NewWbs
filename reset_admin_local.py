from getpass import getpass
from pathlib import Path
import sqlite3
from werkzeug.security import generate_password_hash

db_path = Path(__file__).resolve().with_name("time_tracker.db")
new_password = getpass("رمز جدید admin: ")

if not new_password:
    raise SystemExit("رمز نمی‌تواند خالی باشد.")

with sqlite3.connect(db_path) as conn:
    result = conn.execute(
        "UPDATE users SET password = ? WHERE username = 'admin'",
        (generate_password_hash(new_password),),
    )
    if result.rowcount != 1:
        raise SystemExit("کاربر admin پیدا نشد.")
    conn.commit()

print("رمز admin در دیتابیس لوکال بازنشانی شد.")