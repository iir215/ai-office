# Rebuilding the server from scratch

The old VPS (46.8.194.222) was lost in December 2026 with no backup. These steps bring the
system up on a fresh Ubuntu 24.04 VPS. Every secret must be new (the old ones are compromised).

1. **VPS**: Ubuntu 24.04, 2+ vCPU, 4+ GB RAM, 40+ GB disk. Add your SSH public key when ordering.
2. **Harden**: copy `bootstrap.sh` and run `sudo bash bootstrap.sh` (firewall 22/80/443, keys-only
   SSH, fail2ban, auto security updates, Docker). Log out and in again.
3. **Code**: `git clone https://github.com/iir215/ai-office.git ~/ai-office`.
4. **Secrets** (typed by the owner on the server, never sent in chat):
   - `~/ai-office/.env`: `POSTGRES_PASSWORD=<openssl rand -hex 24>`
   - `~/ai-office/backend/.env`: from `backend/.env.example`, same DB password in `DATABASE_URL`.
5. **Start**: `docker compose up -d --build`.
6. **Data** (each `docker compose exec -T api python3 - < scripts/<name>.py`):
   `setup_bonch.py` → `setup_baursak.py` → `apply_brand_knowledge.py` → `restore_prompt_addons.py`
   → `seed_menu.py`. Put the Bonch company id printed by `setup_bonch.py` into `SHOP_COMPANY_ID`
   and restart `api shop_bot`.
7. **Owner login**: `scripts/create_owner.py` (see its docstring; asks for the password).
8. **Web**: `nginx-aionbusiness.conf` → `/etc/nginx/sites-enabled/`, `sudo certbot --nginx -d aionbusiness.uz`,
   point the Cloudflare A record to the new IP, SSL mode "Full (strict)".
9. **Backups**: cron for `backup.sh` (03:30 daily) and `pull_backup.ps1` on the owner's PC.
10. **Reconnect**: Instagram (OAuth link, `scripts/instagram_connect_link.py`), POS reader login
    (Telethon, new session), YesPOS archive import (`python -m app.pos_archive_import <xlsx> <company id>`),
    photo library (send photos to the aion bot again; update the mascot photo number in
    `apply_brand_knowledge.py`).
