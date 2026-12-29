from __future__ import annotations

import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.devopsmind.auth.user_service import UserService
from src.devopsmind.database.sqlite import init_db
from src.devopsmind.config import settings


init_db(settings.DB_PATH)
login_id = input("First Admin User ID: ").strip()
password = getpass.getpass("Admin password: ")
confirmation = getpass.getpass("Confirm password: ")
if password != confirmation:
    raise SystemExit("Passwords do not match")

try:
    user = UserService(settings.DB_PATH).bootstrap_admin(login_id, password)
except ValueError as exc:
    raise SystemExit(str(exc))
print(f"Admin created: {user['login_id']} ({user['user_id']})")
