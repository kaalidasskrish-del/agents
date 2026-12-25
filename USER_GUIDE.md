# QA Platform: user guide

## Start
- Windows: double-click `run.bat`, then open http://127.0.0.1:8080 and create the admin account.
- Docker: `docker compose up -d --build`, then `docker compose exec qa python platform/manage.py create-admin yourname`.

## Run a check
1. Sign in and choose **New run**.
2. Pick a source (Git, folder, ZIP, path or demo), describe what changed and choose checks.
3. Watch the stages. Open one to read its findings.
4. An approver approves or rejects a run that passes the quality gate.

## Accounts
Admins add users in **Settings**. Roles: viewer, tester, approver, admin.
Forgotten password: `python platform/manage.py reset-password NAME`

## If something looks wrong
- "Not checked": a scanner (gitleaks, semgrep or pip-audit) is missing. Approval stays blocked.
- A run shows failed after a restart: it was interrupted. Start it again.

## Limits
Project tests run unsandboxed, so load only code you trust. Do not expose the app to the internet without HTTPS.
