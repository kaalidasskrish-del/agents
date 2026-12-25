"""Security Agent: SAST, DAST, dependency scan, secret & config checks with severity filtering."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


SECRET_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("aws_access_key", re.compile(r"AKIA[0-9A-Z]{16}"), "critical"),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----"), "critical"),
    ("hardcoded_secret", re.compile(r"""(?i)(?:api_key|secret_key|password|auth_token)\s*=\s*["'][^"'\s]{12,}["']"""), "critical"),
    ("github_token", re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}"), "critical"),
]

CONFIG_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("ssl_verify_disabled", re.compile(r"verify\s*=\s*False"), "high"),
    ("privileged_container", re.compile(r"privileged\s*:\s*true", re.IGNORECASE), "critical"),
    ("debug_enabled", re.compile(r"DEBUG\s*=\s*True"), "medium"),
]

SCAN_EXTENSIONS = {".py", ".js", ".ts", ".yml", ".yaml", ".json", ".env", ".toml", ".ini"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".pytest_cache", "evidence", "venv", ".venv"}

REQUIRED_SECURITY_HEADERS = [
    "x-content-type-options",
    "x-frame-options",
]


@dataclass
class SecurityFinding:
    tool: str
    category: str  # secrets | sast | dependencies | config | dast
    severity: str  # critical | high | medium | low | info
    message: str
    location: str = ""


@dataclass
class SecurityReport:
    status: str  # PASS | FAIL
    block_on: list[str] = field(default_factory=lambda: ["critical"])
    critical_count: int = 0
    high_count: int = 0
    medium_count: int = 0
    low_count: int = 0
    findings: list[dict[str, Any]] = field(default_factory=list)
    checks_run: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _iter_repo_files(root: Path):
    for path in root.rglob("*"):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        if path.is_file() and (path.suffix.lower() in SCAN_EXTENSIONS or path.name == "Dockerfile"):
            yield path


def scan_secrets_and_config(root: Path, use_gitleaks: bool = True, env: dict[str, str] | None = None, timeout: int = 300) -> tuple[list[SecurityFinding], dict[str, str]]:
    """Run gitleaks (if installed) plus built-in secret & insecure-config checks."""
    findings: list[SecurityFinding] = []
    checks: dict[str, str] = {}

    if use_gitleaks and shutil.which("gitleaks"):
        try:
            r = subprocess.run(
                ["gitleaks", "dir", str(root), "--redact", "--no-banner"],
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            checks["secrets_gitleaks"] = "pass" if r.returncode == 0 else "fail"
            if r.returncode != 0:
                findings.append(SecurityFinding(
                    tool="gitleaks",
                    category="secrets",
                    severity="critical",
                    message=(r.stdout + r.stderr).strip()[:500] or "Potential secret detected by gitleaks",
                    location=str(root),
                ))
        except subprocess.TimeoutExpired:
            checks["secrets_gitleaks"] = "timeout"
            findings.append(SecurityFinding("gitleaks", "secrets", "high", f"gitleaks timed out after {timeout}s"))
    else:
        checks["secrets_gitleaks"] = "builtin_fallback"

    # Built-in pattern scan for secrets & config issues
    for file_path in _iter_repo_files(root):
        try:
            text = file_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = str(file_path.relative_to(root))
        for line_no, line in enumerate(text.splitlines(), start=1):
            if "example" in line.lower() or "placeholder" in line.lower():
                continue
            for name, pattern, sev in SECRET_PATTERNS:
                if pattern.search(line):
                    findings.append(SecurityFinding(
                        tool="builtin-secret-scan",
                        category="secrets",
                        severity=sev,
                        message=f"Matched {name} pattern",
                        location=f"{rel}:{line_no}",
                    ))
            for name, pattern, sev in CONFIG_PATTERNS:
                if pattern.search(line):
                    findings.append(SecurityFinding(
                        tool="builtin-config-scan",
                        category="config",
                        severity=sev,
                        message=f"Insecure config: {name}",
                        location=f"{rel}:{line_no}",
                    ))

    checks["config_scan"] = "pass" if not any(f.category == "config" and f.severity == "critical" for f in findings) else "fail"
    return findings, checks


def scan_sast(root: Path, env: dict[str, str] | None = None, timeout: int = 300) -> tuple[list[SecurityFinding], str]:
    """Run Semgrep SAST scan if installed, parsing severity from JSON output."""
    if not shutil.which("semgrep"):
        return [], "skipped_not_installed"

    try:
        r = subprocess.run(
            ["semgrep", "scan", "--config", "auto", "--json", "--exclude", "evidence", str(root)],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return [SecurityFinding("semgrep", "sast", "high", f"semgrep timed out after {timeout}s")], "timeout"

    findings: list[SecurityFinding] = []
    try:
        payload = json.loads(r.stdout or "{}")
        for item in payload.get("results", []):
            raw_sev = str(item.get("extra", {}).get("severity", "WARNING")).upper()
            sev = "critical" if raw_sev in ("ERROR", "CRITICAL") else "medium" if raw_sev == "WARNING" else "low"
            findings.append(SecurityFinding(
                tool="semgrep",
                category="sast",
                severity=sev,
                message=item.get("extra", {}).get("message", item.get("check_id", "SAST finding")),
                location=f"{item.get('path', '')}:{item.get('start', {}).get('line', '')}",
            ))
        return findings, "ran" if r.returncode in (0, 1) and not payload.get("errors") else "error"
    except json.JSONDecodeError:
        if r.returncode != 0:
            findings.append(SecurityFinding("semgrep", "sast", "high", (r.stderr or r.stdout)[:500]))
        return findings, "error"


def scan_dependencies(root: Path, env: dict[str, str] | None = None, timeout: int = 300) -> tuple[list[SecurityFinding], str]:
    """Run pip-audit on requirements.txt if installed."""
    req_file = root / "requirements.txt"
    if not req_file.exists():
        return [], "skipped_no_requirements"
    if not shutil.which("pip-audit"):
        return [], "skipped_not_installed"

    try:
        r = subprocess.run(
            ["pip-audit", "-r", str(req_file), "--format", "json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return [SecurityFinding("pip-audit", "dependencies", "high", f"pip-audit timed out after {timeout}s")], "timeout"

    findings: list[SecurityFinding] = []
    try:
        payload = json.loads(r.stdout or "{}")
        deps = payload.get("dependencies", []) if isinstance(payload, dict) else payload
        for dep in deps:
            for vuln in dep.get("vulns", []):
                findings.append(SecurityFinding(
                    tool="pip-audit",
                    category="dependencies",
                    severity="critical",
                    message=f"{dep.get('name')}=={dep.get('version')}: {vuln.get('id')} {vuln.get('description', '')[:120]}",
                    location=str(req_file.name),
                ))
    except json.JSONDecodeError:
        if r.returncode != 0:
            findings.append(SecurityFinding("pip-audit", "dependencies", "high", (r.stderr or r.stdout)[:500]))
        return findings, "error"
    return findings, "ran"


def scan_dast(target_url: str | None, timeout: int = 10) -> tuple[list[SecurityFinding], str]:
    """Run lightweight DAST checks against a live URL (headers, sensitive paths, stack trace leaks)."""
    if not target_url:
        return [], "skipped_no_target_url"

    base = target_url.rstrip("/")
    findings: list[SecurityFinding] = []

    try:
        req = urllib.request.Request(base, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            body = resp.read(8192).decode("utf-8", errors="ignore")

            for hdr in REQUIRED_SECURITY_HEADERS:
                if hdr not in headers:
                    findings.append(SecurityFinding(
                        tool="builtin-dast",
                        category="dast",
                        severity="medium",
                        message=f"Missing recommended security header: {hdr}",
                        location=base,
                    ))

            if "traceback (most recent call last)" in body.lower():
                findings.append(SecurityFinding(
                    tool="builtin-dast",
                    category="dast",
                    severity="critical",
                    message="Unhandled stack trace leaked in HTTP response",
                    location=base,
                ))
    except urllib.error.URLError as exc:
        findings.append(SecurityFinding(
            tool="builtin-dast",
            category="dast",
            severity="high",
            message=f"DAST target unreachable: {exc}",
            location=base,
        ))
        return findings, "unreachable"

    # Probe common exposed sensitive endpoints
    for sensitive_path in ("/.env", "/.git/config"):
        probe_url = f"{base}{sensitive_path}"
        try:
            with urllib.request.urlopen(urllib.request.Request(probe_url, method="GET"), timeout=timeout) as resp:
                if resp.status == 200:
                    findings.append(SecurityFinding(
                        tool="builtin-dast",
                        category="dast",
                        severity="critical",
                        message=f"Exposed sensitive resource at {sensitive_path} (HTTP 200)",
                        location=probe_url,
                    ))
        except urllib.error.HTTPError:
            pass
        except urllib.error.URLError:
            pass

    return findings, "ran"


def run_security_checks(
    root: Path | str = ".",
    *,
    dast_url: str | None = None,
    block_on: tuple[str, ...] = ("critical",),
    env: dict[str, str] | None = None,
    timeout: int = 300,
) -> SecurityReport:
    """Execute SAST, DAST, dependency, secret, and config checks and evaluate release gate."""
    repo_root = Path(root).resolve()
    all_findings: list[SecurityFinding] = []
    checks_run: dict[str, str] = {}

    sec_findings, sec_checks = scan_secrets_and_config(repo_root, env=env, timeout=timeout)
    all_findings.extend(sec_findings)
    checks_run.update(sec_checks)

    sast_findings, sast_status = scan_sast(repo_root, env=env, timeout=timeout)
    all_findings.extend(sast_findings)
    checks_run["sast"] = sast_status

    dep_findings, dep_status = scan_dependencies(repo_root, env=env, timeout=timeout)
    all_findings.extend(dep_findings)
    checks_run["dependencies"] = dep_status

    dast_findings, dast_status = scan_dast(dast_url or os.getenv("DAST_TARGET_URL"))
    all_findings.extend(dast_findings)
    checks_run["dast"] = dast_status

    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for f in all_findings:
        if f.severity in counts:
            counts[f.severity] += 1

    blocking_severities = set(block_on)
    blocked = any(f.severity in blocking_severities for f in all_findings)

    return SecurityReport(
        status="FAIL" if blocked else "PASS",
        block_on=list(block_on),
        critical_count=counts["critical"],
        high_count=counts["high"],
        medium_count=counts["medium"],
        low_count=counts["low"],
        findings=[asdict(f) for f in all_findings],
        checks_run=checks_run,
    )
