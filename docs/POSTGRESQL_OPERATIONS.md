# Atlas AI — PostgreSQL Backup, Restore, and Encryption Key Operations

## 1. Backup (PostgreSQL + Encrypted Local Assets)
Back up BOTH the PostgreSQL database (`atlas_ai`) and the local encryption key / encrypted document directories:

```powershell
# 1) Logical PostgreSQL backup (run with atlas_app credentials via PGPASSWORD)
& "C:\Program Files\PostgreSQL\19\bin\pg_dump.exe" -h localhost -p 5432 -U atlas_app -d atlas_ai -n public --no-owner --no-privileges -f data\backups\atlas_ai_backup.sql
```

Also back up (separately, with restricted access):
- Encryption key: `APP_SECRET_KEY` (from `.env` / secrets manager) or `data/.secret_key`.
- Session signing key: `WEB_SESSION_SECRET` or `data/.web_session_secret`.
- Private encrypted documents: `data/knowledge_docs/` and `data/web_uploads/`.
- Local schema caches (reproducible, optional): `data/schema_understanding_cache.jsonl`, `data/sql_generation_schema.json`.

> **Important:** Database credentials (`database_connections.password_enc`), SMTP passwords (`email_accounts.password_enc`), and uploaded documents (`data/knowledge_docs/*.enc`) are Fernet-encrypted. Restoring `atlas_ai` without the matching `APP_SECRET_KEY` / `data/.secret_key` will prevent decrypting stored credentials and documents.

## 2. Restore into a Target Database
```powershell
& "C:\Program Files\PostgreSQL\19\bin\psql.exe" -h localhost -p 5432 -U atlas_app -d atlas_ai_restore -v ON_ERROR_STOP=1 -f data\backups\atlas_ai_backup.sql
```

## 3. Zero-Downtime Encryption Key Rotation
`email_service/crypto.py` uses `cryptography.fernet.MultiFernet`:
1. Generate a new Fernet key: `.\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
2. Set `APP_PREVIOUS_SECRET_KEY=<old-key>` and `APP_SECRET_KEY=<new-key>` in `.env`.
3. Restart Atlas — existing ciphertext decrypts with the old key while new writes encrypt with the new key.
4. Once all stored credentials and documents are re-encrypted under the new key, remove `APP_PREVIOUS_SECRET_KEY`.
