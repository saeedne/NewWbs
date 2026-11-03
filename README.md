# WBS

## منابع پروژه

- ریپازیتوری GitHub: [saeedne/WBS](https://github.com/saeedne/WBS)
- ریپازیتوری برنامه: [saeedne/NewWbs](https://github.com/saeedne/NewWbs)

## راه‌اندازی امن

- برای محیط عملیاتی، متغیر محیطی `FLASK_SECRET_KEY` را با یک مقدار تصادفی و محرمانه تنظیم کنید. در اجرای محلی، برنامه کلید را در فایل محلی `.flask_secret_key` نگه می‌دارد؛ این فایل وارد Git نمی‌شود.
- در نصب تازه، رمز مدیر را با متغیر `INITIAL_ADMIN_PASSWORD` تعیین کنید. اگر تنظیم نشود، رمز تصادفی در ترمینال اولین اجرا نمایش داده می‌شود.
- پایگاه‌های داده و فایل‌های رسید محلی در Git ثبت نمی‌شوند.

## استقرار روی هاست

راهنمای تنظیم cPanel و Passenger در [CPANEL_DEPLOYMENT.md](CPANEL_DEPLOYMENT.md) قرار دارد.
