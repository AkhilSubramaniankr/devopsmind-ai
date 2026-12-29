# Local Authentication

DevOpsMind AI uses a local SQLite-backed authentication system. It does not use public registration or cloud identity providers.

## Initialize the first Administrator

```powershell
& .\.venv\Scripts\python.exe scripts\bootstrap_admin.py
```

Enter a unique User ID and password interactively. The password is hashed with Argon2id and the internal ownership ID is an application-generated UUID.

The first Administrator can also be created from the login page when no account exists.

## Password policy

- Users and Administrators may choose passwords of any non-empty length; there is no application-defined maximum.
- Choose a strong, unique password or passphrase.
- Passwords are never stored in plaintext.
- Password resets and password changes revoke existing sessions.
- Failed login attempts are rate-limited for 15 minutes.

## Login, logout, and sessions

- Sign in from the Streamlit login page.
- Sessions expire after 480 minutes.
- Logout revokes the server-side session immediately.
- Deactivating an account revokes that user's sessions.

## Account operations and authorization

Administrators can create users, assign admin/user roles, activate or deactivate accounts, and reset passwords from **Account Administration**. These operations are enforced in `UserService` using the authenticated internal actor ID; navigation visibility is not a security boundary.

Normal users cannot create accounts, promote themselves or others, activate/deactivate accounts, or reset another user's password. A normal user may change only their own password. Account actions and denied authorization attempts are recorded in `security_audit_logs`.
