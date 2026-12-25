# Setup, inputs and next steps

## Install (from the project folder)
    python -m venv .venv
    .venv\Scripts\activate            (Mac/Linux: source .venv/bin/activate)
    pip install -r platform/requirements.txt -r test-data-agent/requirements.txt
    pip install semgrep
    Install gitleaks (8.19 or newer): https://github.com/gitleaks/gitleaks/releases
    python -m uvicorn app:app --app-dir platform --port 8080

Without gitleaks, semgrep and pip-audit, security shows "Not checked" and approval is blocked. This is intended.
Run tests: python -m pytest platform cicd-orchestrator-security-agent -q

## What you give the app for your own project
| Input | When needed |
|---|---|
| ZIP, folder, local path or Git URL | Always |
| Tests in the project (pytest or npm test) | So something is actually tested |
| OpenAPI file and the running API address | API tests |
| Live site address | Optional header and exposure scan |

Only load projects you trust: their tests run on your computer.

## Done in this package (P0 truthfulness)
Upload/clone secret scan, "Not checked" for missing tools, approval blocked for unchecked items,
no self-testing in place of your API, real test data status, locked decisions,
setup errors separated for UI and pytest, the failing test fixed.

## Still to build, with resources
| Item | Resource |
|---|---|
| Login and roles | https://fastapi.tiangolo.com/tutorial/security/ |
| Isolate uploaded code | https://docs.docker.com/ |
| Safe inputs and secret redaction | https://owasp.org/www-project-application-security-verification-standard/ |
| Keep run history | https://docs.python.org/3/library/sqlite3.html |
| Job queue, cancel, timeouts | https://docs.celeryq.dev/ |
| UI tests on your site | https://playwright.dev/ |
| Accessibility checks | https://github.com/dequelabs/axe-core |
| Block pull requests | https://docs.github.com/actions |
| Semgrep rules | https://semgrep.dev/docs/ |
| Dependency audit | https://github.com/pypa/pip-audit |

Also pending: coverage gate, user-defined test data schema, LLM test design (needs an API key or local model),
splitting app.py, Dockerfile.

## Added later: AI, history and approval key
AI (free and local): install Ollama from https://ollama.com, run `ollama pull llama3.1`, then set
    QA_LLM_URL=http://localhost:11434/v1
    QA_LLM_MODEL=llama3.1
A hosted service also works: set its OpenAI-compatible URL, model and QA_LLM_KEY.
Set QA_APPROVAL_KEY to require a password for approve and reject (one shared key, not user accounts).
Windows PowerShell example:  $env:QA_APPROVAL_KEY="choose-a-long-secret"
Run history is saved in evidence/platform_runs/history.db.
These replace the "Login" (partly), "Keep run history" and "LLM test design" items above.

## Sign-in and roles
On first start, open http://127.0.0.1:8080 on the server machine and create the admin account.
Roles: viewer (read), tester (start and stop runs), approver (approve or reject), admin (users, clear emergency stop).
Sessions last 8 hours. Accounts are kept in evidence/users.db; do not commit or share it. Use HTTPS if others connect over a network.
