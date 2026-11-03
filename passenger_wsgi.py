"""WSGI entry point used by cPanel's Phusion Passenger application runner."""
import os
import sys

APP_ROOT = os.path.dirname(os.path.abspath(__file__))
if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)

from app import app as application  # noqa: E402
