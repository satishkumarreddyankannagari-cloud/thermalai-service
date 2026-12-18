# ThermalAI backend | Developer local validation

## 1. Purpose

Run the same security and changed-code checks on each developer's laptop before opening a PR. This is the **local pilot**: no Azure pipeline changes, deployment, SonarQube server installation or project token are required. Manual local validation is the initial procedure; Git hooks are optional until the team approves the pilot. This package is for the Python backend only.

## 2. One-time setup (Windows PowerShell)

Prerequisites: approved Git access, Python 3.12, Docker Desktop running Linux containers (or approved Docker Engine), enough disk for the scanner and test images, network access to the organization's approved package/advisory/rule registries. Do not use production credentials. Run from the repository root.

```powershell
python --version
git --version
docker info --format '{{.OSType}}'
```

Expect Python 3.12.x and `linux`. In a fresh checkout:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt -r requirements-security.txt
python -m pip check
python -m unittest discover -s scripts/tests -v
docker pull semgrep/semgrep:1.187.0
docker pull ghcr.io/gitleaks/gitleaks:v8.30.1
```

If an existing Python 3.12 project venv is healthy, activate it instead of recreating it. `requirements.txt` already specifies pytest 9.0.3 and pytest-cov 6.1.0; the security requirements intentionally do not replace those versions. The supplied tool/image pins are pilot candidates. Stop and report installation, registry or dependency resolution errors; do not silently change application dependencies or use an unapproved mirror. Semgrep downloads public rules; pip-audit accesses vulnerability/package services. Obtain company approval for those accesses. No Cycode, Snyk or ZAP is involved.

## 3. What developers do after implementing a story

1. Verify the feature manually in the approved local application environment (if required). Use synthetic data and isolated services. The security script does not launch the backend or deployment Compose stack.
2. Add/update unit tests for the changed Python functions in `tests/`. Save source and tests.
3. Fetch the intended target branch and stage intended new source/test files after reviewing them. Full mode compares the working tree with the merge base of `origin/development`; it includes committed, staged and unstaged tracked changes. New untracked app/test files must be staged, or validation stops rather than silently missing them.

```powershell
git fetch origin development
git status --short
# Stage only the reviewed source/test files; examples:
# git add -- app/modules/example/service.py tests/test_example.py
```

4. Run the full check:

```powershell
.\scripts\security-check.ps1
```

Equivalent on Windows, Linux or macOS from the activated Python environment:

```text
python scripts/security_check.py
```

To run only application tests and generate fresh coverage (does not enforce changed-code coverage or security gates):

```powershell
.\scripts\security-check.ps1 -Mode test
```

To scan only staged Git changes for secrets:

```powershell
.\scripts\security-check.ps1 -Mode staged
```

The first test run automatically builds a reusable, separate Python 3.12 test image using `requirements.txt`. It is rebuilt when the manifest or dedicated test Dockerfile changes. Tests run in a disposable copy of app/ and tests/ with no `.env`, no host database credentials, dummy service settings, and `docker run --network none`. Docker's loopback remains available inside the container for normal test runtime behavior. No production containers are started. The original deployment Dockerfile and docker-compose.yml are not used. The image build downloads dependencies; the test run itself has no external network. Do not use the Docker socket or additional service mounts to bypass this isolation.

## 4. What each check does

| Check | Required in proposed local policy? | What it checks |
| --- | --- | --- |
| Bandit | Yes | Full app/ Python source; medium-or-higher severity and confidence. Separate all-findings report is advisory. |
| Semgrep | Yes | Full app/ against Python and OWASP Top Ten registry rule packs. Findings and scanner errors fail the check. |
| pip-audit | Yes | Known vulnerabilities in dependencies resolved from requirements.txt. |
| Gitleaks | Yes | Staged and unstaged tracked changes, plus commits after the comparison base; secrets redacted in reports. |
| Radon | Advisory | Cyclomatic complexity and maintainability. Review complex code; no arbitrary blocking threshold. |
| pytest | Yes | Existing application tests, including mocked services and SQLite fixtures. |
| Changed-code coverage | Yes | Minimum 80% changed executable Python line coverage AND combined changed line/branch-arc coverage. |
| diff-cover | Advisory | Additional changed-line HTML report. |

The coverage check uses Git and coverage.py JSON, not SonarQube's new-code baseline or proprietary metric. A SonarQube 89.3% result does not automatically mean this different check passes. Missing coverage data or changed excluded lines fail closed. No changed executable Python code is reported as N/A, not as measured 100%. This gate does not measure JavaScript/HTML coverage. Full-repository security scans can expose pre-existing findings; agree on remediation/approved exceptions before team-wide enforcement. These proposed policy thresholds need team approval.

## 5. Review the output and fix issues

Each execution creates a new timestamped folder under `security-reports/`. Terminal output shows PASS/FAIL plus the relevant log path. Open that run's `summary.json` first; then open the failed tool's report/log. Reports may contain code excerpts, so keep them restricted.

| File | Action |
| --- | --- |
| bandit.json / bandit-all.json | Review issue, rule, file, line, severity and confidence; correct unsafe patterns. |
| semgrep.json | Review rule message and location; fix the issue or document approved exception. |
| pip-audit.json | Review package/advisory/fix versions; upgrade compatible dependencies and rerun tests. |
| gitleaks-*.json | Review redacted location; remove exposed credentials and rotate/revoke real secrets. |
| radon-complexity.json / radon-maintainability.json | Review complexity/maintainability risks. |
| pytest.log / pytest.xml | Review failing test names and tracebacks. |
| changed-coverage.json | Review missing line numbers and branch arcs by file, add behavior-focused tests. |
| htmlcov/index.html | Overall coverage report; distinct from changed-code coverage. |
| baseline.txt | Git comparison commit and HEAD for the run. |
| summary.json | Final status and per-check exit codes; nonzero mandatory checks fail validation. |

Fresh coverage.xml and coverage.json are also copied to the repository root for optional SonarScanner use; previous root copies are archived in the current timestamped report directory. Do not use a report from failing tests as proof of a passing Quality Gate. Rerun the complete command after corrections. Do not lower thresholds, exclude genuine code, disable security rules or skip failing tests to force a pass.

## 6. Commit and push

Review your Git diff. Commit the application changes and corresponding test source, not generated reports. `.gitignore` and `.dockerignore` exclude the generated files from normal Git tracking and Docker build context. Already tracked files need separate review/removal from the index; see INSTALL_SECURITY.md. Never commit `.env`, tokens, reports or cache files.

```powershell
git status --short
git diff --cached --stat
# Stage any additional reviewed fixes and tests, then commit using team conventions.
# git commit -m "Implement story and regression tests"
# git push origin HEAD
```

Raise a PR to development only after the team-approved local checks and required reviews are satisfied. During the pilot, do not merge the branch until the second-laptop run is reviewed. Local hooks cannot replace later server-side PR enforcement.

## 7. Optional automatic Git checks (after manual validation succeeds)

If the repository has existing hooks or pre-commit configuration, merge/review them first. In the active venv:

```powershell
python -m pre_commit validate-config
python -m pre_commit install --hook-type pre-commit --hook-type pre-push
```

Pre-commit scans staged secrets; pre-push runs all required checks with a clean working tree. The pre-push default assumes development as the target and is for ordinary feature-branch pushes. If installation fails or an existing hook conflicts, ask the maintainer. Do not routinely bypass failed checks. Uninstall only the hooks installed by this pilot if the maintainer directs it; retain existing project hooks.

## 8. Dynamic SQL and Schema Changes

The asset configuration module provisions per-asset-type tables and fields at
runtime. This requirement does not justify interpolating untrusted input:

- Dynamic table names must pass `validate_dynamic_table_name`, which requires a
  full match against the `asset_` table-name format.
- Dynamic field names must pass strict identifier validation, and SQL types
  must come from the fixed approved type mapping.
- Identifiers in unavoidable dynamic `ALTER TABLE` statements are quoted by
  SQLAlchemy's active-dialect identifier preparer. Values remain bound
  parameters.
- Table creation and reads use SQLAlchemy Core/schema constructs. Site
  coordinate migrations use fixed statements.
- Do not add a blanket Semgrep exclusion or inline suppression for
  `python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text`.
  If a future scan still reports a finding on a remaining validated dynamic
  `ALTER TABLE`, request security-reviewer approval for an exception limited to
  that rule and operation, with its validation, quoting, and fixed-type
  evidence attached.

## 9. Troubleshooting

- Python not 3.12: activate the correct venv. Docker not running or Windows containers selected: start Docker Desktop and use Linux containers.
- `origin/development` missing: fetch the target branch; confirm the name with the team. For a different approved target, use `-Target origin/<branch>`.
- Image/dependency build failed: inspect `test-image-build.log`; check registry permissions and compatible dependency versions. Do not alter production dependencies solely for the pilot.
- Test cannot connect to an external service: expected isolation. Mock the dependency or use a separately approved integration-test environment; do not remove the network guard.
- File missing from coverage: check the actual Git diff, tests and fresh report. No automatic coverage exclusions are allowed.
- Security scan finds older issues: distinguish existing from introduced findings and discuss a documented, reviewed policy before enforcing across the team.
- PowerShell execution blocked: use the equivalent `python scripts/security_check.py` command; do not change machine-wide execution policy.

References: https://bandit.readthedocs.io/ · https://github.com/pypa/pip-audit · https://semgrep.dev/docs/ · https://github.com/gitleaks/gitleaks · https://radon.readthedocs.io/ · https://pytest-cov.readthedocs.io/ · https://pre-commit.com/
