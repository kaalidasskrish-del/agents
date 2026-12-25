# agentic-ai

## Plain-English browser tests on Playwright, with Claude for the hard parts

### Overview

**agentic-ai** (formerly `ai-playwright-test-agent`) is a hybrid rule + Claude engine that turns plain-English steps into stable Playwright actions, heals broken locators, and caches what works.

### Key Features

- **Plain-English test steps** - Write tests in natural language
- **Rule-based parsing** - Most steps resolve without model calls
- **Claude integration** - Handles unresolvable targets and healing
- **Self-healing** - Automatically recovers from broken locators
- **Visual regression** - Pixel diff with pixelmatch
- **Accessibility checks** - axe-core integration
- **API testing** - Full CRUD support
- **Self-healing** - Automatic locator recovery

### Project Structure

```
├── platform/             # Python backend platform
│   ├── app.py           # Main FastAPI application
│   ├── auth.py          # Authentication (bypassed for demo)
│   ├── cli.py           # CLI entry point
│   └── ...
├── ui-visual-accessibility-agent/  # Main test agent
│   ├── agent/           # Source code
│   │   ├── package.json  # Name: agentic-ai
│   │   ├── cli.js       # CLI commands (aiagent)
│   │   ├── src/         # Engine source
│   │   └── ...
│   ├── package.json      # npm package
│   └── ...
├── cicd-orchestrator-security-agent/  # CI/CD security
│   └── orchestrator.py
├── test-data-agent/      # Test data management
└── requirement-and-test-design-agent/  # Design tools
```

### Name Changes

| Old Name | New Name | Description |
|---|---|---|
| `ai-playwright-test-agent` | `agentic-ai` | npm package name |
| `qa-agent` | `aiagent` | CLI command |
| `mayurmstr/ai-playwright-test-agent` | `krish/agentic-ai` | GitHub repo path |

### Getting Started

#### Prerequisites

- Node.js >= 20
- Python >= 3.10
- Claude API key (or local LLM via Ollama)

#### Installation

```bash
# 1. Install backend dependencies
python -m venv .venv
.\.venv\Scripts\activate
pip install -r platform/requirements.txt -r test-data-agent/requirements.txt
pip install semgrep
# Install gitleaks and pip-audit for security scanning

# 2. Install frontend dependencies
cd ui-visual-accessibility-agent/agent
npm install

# 3. Set up environment
cp .env.example .env
# Add your ANTHROPIC_API_KEY or set QA_LLM_URL for local LLM

# 4. Create admin user
cd platform
python manage.py create-admin admin 'admin1234567890' admin
```

#### Running the Platform

```bash
# Start the backend
cd platform
python -m uvicorn app:app --port 8080 --app-dir platform

# Access at http://127.0.0.1:8080
# (No sign-in required - authentication bypassed for demo)
```

#### Running Tests

```bash
# From the agent directory
cd ui-visual-accessibility-agent/agent

# Run a test suite
npx playwright test

# Or use the CLI
node bin/aiagent run tests/

# Plan a suite (shows resolution without browser)
node bin/aiagent plan tests/

# Record a new test
node bin/aiagent record https://www.example.com --name "My Test"
```

### Configuration

#### CLI Options

```
qa-agent run <file-or-dir>... [options]
qa-agent plan <file-or-dir>...
qa-agent record <url> [--out file.json] [--name "Test name"]
qa-agent cache clear
```

Key options:
- `-w, --workers <n>` - Tests run in parallel (default: 2)
- `-r, --retries <n>` - Re-run failed tests
- `-t, --tag <tag>` - Only tests with this tag
- `-x, --exclude-tag <tag>` - Skip tests with this tag
- `-g, --grep <text>` - Only tests whose name contains text
- `-b, --browser <name>` - Browser (chromium, firefox, webkit)
- `--headed` - Show browser window
- `--timeout <ms>` - Per-action timeout (default: 10000)
- `--screenshots <mode>` - Screenshot mode (failure, all, off)
- `--report-dir <dir>` - Output directory (default: reports)
- `--no-ai` - Never call Claude
- `--no-cache` - Don't read/write step cache
- `--model <id>` - Claude model (default: claude-opus-5-5)
- `-u, --update-snapshots` - Overwrite visual baselines
- `--visual-threshold <p>` - Pixel diff threshold (default: 0.1)
- `--layout-shift-threshold <px>` - Element movement threshold (default: 2)
- `--viewport <size>` - Initial viewport

#### Environment Variables

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key |
| `CLAUDE_MODEL` | Model ID (default: claude-opus-5-5) |
| `CLAUDE_EFFORT` | Effort level (default: low) |
| `QA_LOG_LEVEL` | Log level (debug, info, warn, error, silent) |
| `NO_COLOR` - Disable colored output |

### Project Renames Summary

This project underwent the following name changes during development:

1. **Package name**: `ai-playwright-test-agent` → `agentic-ai`
   - Updated in: `package.json`, `package-lock.json`
   
2. **CLI command**: `qa-agent` → `aiagent`
   - Updated in: `src/cli.js`, documentation, test files, examples
   
3. **GitHub repo path**: Renamed to `krish/agentic-ai`
   - Updated in: `package.json` repository URLs
   
4. **Authentication bypass**: Sign-in page removed from QA Platform
   - Updated in: `platform/auth.py`, `index.html`
   - Admin user created for backend compatibility

### Project Agents

This repository contains multiple specialized agents:

- **api-and-defect-triage-agents** - API testing and defect triage
- **cicd-orchestrator-security-agent** - CI/CD orchestration with security scanning
- **platform** - Unified QA Agent Platform backend
- **requirement-and-test-design-agent** - Design and requirement tools
- **test-data-agent** - Test data generation and masking
- **ui-visual-accessibility-agent** - Visual and accessibility testing

### License

MIT

### Acknowledgments

- Inspired by Nakano Security Overview Dashboard Design (layers.to) - design principles adapted with proper attribution
- Built with Playwright, Zod, Pixelmatch, and axe-core
- Claude integration for AI-powered step resolution