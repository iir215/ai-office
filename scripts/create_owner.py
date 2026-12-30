"""Creates the roles and the owner's admin login on an empty database (there is no sign-up
page: every other user is added from the web UI or by the Director in Telegram).

Run it yourself on the server - it asks for the password, which is never printed or stored
in plain text:

    docker compose cp scripts/create_owner.py api:/tmp/create_owner.py
    docker compose exec -e PYTHONPATH=/app -w /app api python /tmp/create_owner.py \
        --company "Bonch burgers" --email you@example.com --name "Ильхом" --telegram-chat-id 123456789

--telegram-chat-id is your numeric Telegram id (send /start to @userinfobot to see it); with it
the aion bot recognises you at once. Re-running for the same email only updates the company,
name and Telegram id; add --reset-password to set a new password.
"""
import argparse
import getpass

import bcrypt

from app.db.session import SessionLocal
from app.models.allowed_email import AllowedEmail
from app.models.company import Company
from app.models.role import Role
from app.models.user import User

ROLES = ["admin", "manager", "employee"]

parser = argparse.ArgumentParser()
parser.add_argument("--company", required=True)
parser.add_argument("--email", required=True)
parser.add_argument("--name", required=True)
parser.add_argument("--telegram-chat-id")
parser.add_argument("--role", default="admin", choices=ROLES)
parser.add_argument("--reset-password", action="store_true")
args = parser.parse_args()

db = SessionLocal()
for name in ROLES:
    if not db.query(Role).filter(Role.name == name).first():
        db.add(Role(name=name))
db.commit()

company = db.query(Company).filter(Company.name == args.company).first()
if company is None:
    raise SystemExit(f"company {args.company!r} not found: run scripts/setup_bonch.py / setup_baursak.py first")
role = db.query(Role).filter(Role.name == args.role).one()

user = db.query(User).filter(User.email.ilike(args.email)).first()
if user is None or args.reset_password:
    password = getpass.getpass("Password for the web login: ")
    if len(password) < 10 or password != getpass.getpass("Repeat: "):
        raise SystemExit("passwords differ or shorter than 10 characters")
    password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
if user is None:
    user = User(email=args.email, password_hash=password_hash, is_active=True, company_id=company.id,
                role_id=role.id, full_name=args.name)
    db.add(user)
elif args.reset_password:
    user.password_hash = password_hash
user.company_id = company.id
user.role_id = role.id
user.full_name = args.name
if args.telegram_chat_id:
    user.telegram_chat_id = str(args.telegram_chat_id)
db.flush()
if not db.query(AllowedEmail).filter(AllowedEmail.email.ilike(args.email)).first():
    db.add(AllowedEmail(email=args.email, added_by_user_id=user.id))
db.commit()
print(f"ok: {args.email} -> {company.name} (id {company.id}), role {args.role}, user id {user.id}")
