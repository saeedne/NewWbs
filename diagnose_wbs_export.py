from getpass import getpass
from pathlib import Path
import sqlite3
from werkzeug.security import generate_password_hash

db_path = Path(__file__).resolve().with_name("time_tracker.db")
if not db_path.is_file():
    raise SystemExit(f"دیتابیس پیدا نشد: {db_path}")

password = getpass("رمز جدید admin: ")
confirmation = getpass("تکرار رمز جدید: ")

if not password or password != confirmation:
    raise SystemExit("رمز خالی است یا دو ورودی یکسان نیستند.")

with sqlite3.connect(f"file:{db_path}?mode=rw", uri=True) as conn:
    cursor = conn.execute(
        "UPDATE users SET password = ? WHERE username = 'admin'",
        (generate_password_hash(password),),
    )
    if cursor.rowcount != 1:
        raise SystemExit("حساب admin پیدا نشد؛ تغییری ذخیره نشد.")
    conn.commit()

print("رمز admin با موفقیت بازنشانی شد.")