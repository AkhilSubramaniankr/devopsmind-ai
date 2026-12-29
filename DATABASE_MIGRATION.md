# Database Migration and Backup

## Automatic migration

Run database initialization before application startup:

```powershell
& .\.venv\Scripts\python.exe -c "from src.devopsmind.database.sqlite import init_db; init_db()"

& .\.venv\Scripts\python.exe scripts\bootstrap_admin.py
```

`init_db()` creates authentication tables and adds ownership columns to existing application tables. Existing data is retained.

## Legacy record handling

Legacy rows have no assigned user. They remain inaccessible to all accounts until an explicit assignment migration is performed. The application never exposes unowned rows to a default or Admin account.

## Backup

Before migration:

```powershell
Copy-Item data\devopsmind.db data\devopsmind.db.pre-auth-migration.<timestamp>.bak
Get-FileHash data\devopsmind.db,data\devopsmind.db.pre-auth-migration.<timestamp>.bak -Algorithm SHA256
```

The repository already contains a timestamped backup created before the authentication migration.

## Restore

Stop the application, replace the database, and restart:

```powershell
Copy-Item data\devopsmind.db data\devopsmind.db.restore-backup
Copy-Item data\devopsmind.db.pre-auth-migration.<timestamp>.bak data\devopsmind.db -Force
```

Verify the restore with:

```powershell
& .\.venv\Scripts\python.exe -c "import sqlite3; c=sqlite3.connect('data/devopsmind.db'); print(c.execute('select count(*) from sqlite_master').fetchone())"
```
