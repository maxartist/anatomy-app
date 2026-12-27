import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("APP_SECRET_KEY", "test-secret-key")
os.environ.setdefault("APP_ACCESS_USERNAME", "access-user")
os.environ.setdefault("APP_ACCESS_PASSWORD", "access-pass")
os.environ.setdefault("ADMIN_ACCESS_USERNAME", "admin-user")
os.environ.setdefault("ADMIN_ACCESS_PASSWORD", "admin-pass")
# Keep the Flask test client on HTTP while production defaults stay Secure.
os.environ.setdefault("ANATOMY_COOKIE_SECURE", "0")
