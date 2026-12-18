"""Shared local/CI security checks; run from an approved Python 3.12 venv.
No automatic installs, commits, pushes, or production service connections.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIN_COVERAGE = 80.0
SEM_IMAGE = 'semgrep/semgrep:1.187.0'
GIT_IMAGE = 'ghcr.io/gitleaks/gitleaks:v8.30.1'
SEMGREP_RULE_TIMEOUT_SECONDS = 120
PYTHON = sys.executable
HUNK = re.compile(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@', re.M)


def git(*args: str) -> str:
    value = subprocess.check_output(['git', *args], cwd=ROOT, text=True, encoding='utf-8')
    return value if '-z' in args else value.strip()


def added_lines(patch: str) -> set[int]:
    result = set()
    for match in HUNK.finditer(patch):
        start, count = int(match[1]), int(match[2] or '1')
        result.update(range(start, start + count))
    return result


def normalize_source_path(path: str) -> str:
    """Normalize coverage paths from Windows, Docker, and coverage.py to app-relative form."""
    normalized = path.replace('\\', '/')
    while normalized.startswith('./'):
        normalized = normalized[2:]
    parts = normalized.split('/')
    if 'app' in parts:
        normalized = '/'.join(parts[parts.index('app'):])
    return normalized


def classify_bandit_advisories(return_code: int, report_path: Path) -> tuple[str, int, str | None]:
    """Distinguish reported low-severity findings from a failed advisory scan."""
    try:
        report = json.loads(report_path.read_text(encoding='utf-8'))
        findings = report.get('results')
        if not isinstance(findings, list):
            raise ValueError('Bandit JSON has no results list.')
    except (OSError, ValueError) as exc:
        return 'scanner_error', 0, f'Unable to validate advisory report: {exc}'

    if findings:
        return 'advisory_findings', len(findings), None
    if return_code == 0:
        return 'passed', 0, None
    return 'scanner_error', 0, f'Bandit exited {return_code} but reported no findings.'


def changed_coverage(data: dict, changes: dict[str, set[int]]) -> dict:
    """Count changed executable lines + branch destinations from changed source lines.
    Fail closed for missing files or branch data. Not identical to SonarQube's metric.
    """
    if not data.get('meta', {}).get('branch_coverage'):
        raise ValueError('Branch coverage was not enabled.')
    files = {}
    for name, value in data['files'].items():
        normalized = normalize_source_path(name)
        if normalized in files:
            raise ValueError(f'Coverage path normalization collision: {normalized}')
        files[normalized] = value
    rows = []
    for path, changed in sorted(changes.items()):
        path = normalize_source_path(path)
        if not changed:
            continue
        if path not in files:
            raise ValueError(f'Changed Python file missing from coverage.json: {path}')
        file = files[path]
        executed = set(file['executed_lines']) & changed
        missing = set(file['missing_lines']) & changed
        excluded = set(file.get('excluded_lines', [])) & changed
        if excluded:
            # Existing excluded lines require an explicit review, not a silent pass.
            raise ValueError(f'Changed excluded lines need review: {path}: {sorted(excluded)}')
        hit_branches = [b for b in file['executed_branches'] if b[0] in changed]
        miss_branches = [b for b in file['missing_branches'] if b[0] in changed]
        rows.append({'file': path, 'covered_lines': len(executed), 'missing_lines': sorted(missing),
                     'covered_branches': len(hit_branches), 'missing_branches': miss_branches})
    hit_lines = sum(r['covered_lines'] for r in rows)
    miss_lines = sum(len(r['missing_lines']) for r in rows)
    hit_branches = sum(r['covered_branches'] for r in rows)
    miss_branches = sum(len(r['missing_branches']) for r in rows)
    total = hit_lines + miss_lines + hit_branches + miss_branches
    line_total = hit_lines + miss_lines
    percent = 100 * (hit_lines + hit_branches) / total if total else None
    line_percent = 100 * hit_lines / line_total if line_total else None
    return {'coverage_percent': percent, 'line_percent': line_percent, 'covered_units': hit_lines + hit_branches,
            'total_units': total, 'target_percent': MIN_COVERAGE, 'files': rows,
            'passed': percent is None or (percent >= MIN_COVERAGE and (line_percent is None or line_percent >= MIN_COVERAGE))}


def test_environment() -> dict[str, str]:
    # Dummy values satisfy known settings in app/core/config.py; the snapshot contains no .env.
    # Docker --network none provides isolation, including native networking.
    env = dict(DB_HOST='db.invalid', DB_PORT='3306', DB_NAME='thermalai_unit_test',
               DB_USERNAME='test_only', DB_PASSWORD='test_only', JWT_SECRET_KEY='unit-test-placeholder-not-a-real-secret',
               MINIO_ENDPOINT='storage.invalid:9000', MINIO_ACCESS_KEY='test_only', MINIO_SECRET_KEY='test_only',
               MINIO_BUCKET_NAME='thermalai-unit-test', MINIO_REPORT_BUCKET_NAME='thermalai-unit-test-reports',
               MINIO_SECURE='true', EMAIL_ENABLED='false', SMTP_HOST='smtp.invalid', SMTP_PORT='587',
               SMTP_USERNAME='', SMTP_PASSWORD='', SMTP_FROM_EMAIL='', SMTP_CA_BUNDLE='',
               CLAMAV_HOST='scanner.invalid', SOLAR_AI_BASE_URL='http://solar.invalid',
               ELECTRIC_AI_BASE_URL='http://electric.invalid', TRANSFORMER_AI_BASE_URL='http://transformer.invalid',
               FRONTEND_BASE_URL='http://frontend.invalid', INVITATION_EMAIL_ENCRYPTION_KEY='',
               MALWARE_SCAN_API_KEY='', PYTHON_DOTENV_DISABLED='1', PYTEST_ADDOPTS='',
               PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', HOME='/tmp', MPLCONFIGDIR='/tmp/matplotlib',
               PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1')
    return env


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=['full', 'staged', 'test'], default='full')
    parser.add_argument('--target', default='origin/development', help='Local comparison ref; fetch first')
    parser.add_argument('--base', help='Explicit trusted comparison commit (CI merge first parent)')
    parser.add_argument('--require-clean', action='store_true')
    args = parser.parse_args()
    os.chdir(ROOT)
    if sys.version_info[:2] != (3, 12):
        print('Use the project Python 3.12 virtual environment.', file=sys.stderr)
        return 2
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    reports = ROOT / 'security-reports' / stamp
    reports.mkdir(parents=True, exist_ok=False)
    results = []

    def run(name, command, *, required=True, stdout_report=None, env=None, cwd=ROOT, defer_status=False):
        print(f'\n--- {name} ---', flush=True)
        execution_error = False
        try:
            # Avoid printing report contents to terminal (some findings include source snippets).
            with (reports / f'{name}.log').open('wb') as log:
                if stdout_report:
                    with (reports / stdout_report).open('wb') as out:
                        proc = subprocess.run(command, cwd=cwd, env=env, stdout=out, stderr=log, check=False, timeout=1800)
                else:
                    proc = subprocess.run(command, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, check=False, timeout=1800)
            rc = proc.returncode
        except (OSError, subprocess.TimeoutExpired) as exc:
            (reports / f'{name}.log').write_text(str(exc), encoding='utf-8')
            rc = 127
            execution_error = True
        outcome = 'scanner_error' if execution_error else ('passed' if rc == 0 else 'failed')
        results.append({
            'check': name,
            'required': required,
            'exit_code': rc,
            'outcome': outcome,
        })
        if not defer_status:
            label = 'PASS' if rc == 0 else 'FAIL' if required else 'SCANNER ERROR'
            print(f'{label} ({rc}) - {reports.name}/{name}.log')
        return rc

    def run_bandit_advisory() -> int:
        report_path = reports / 'bandit-all.json'
        rc = run(
            'bandit-all',
            [PYTHON, '-m', 'bandit', '-r', 'app', '-f', 'json', '-o', str(report_path)],
            required=False,
            defer_status=True,
        )
        result = results[-1]
        if result['outcome'] == 'scanner_error':
            print(f'SCANNER ERROR ({rc}) - {reports.name}/bandit-all.log')
            return rc
        outcome, finding_count, message = classify_bandit_advisories(rc, report_path)
        result['outcome'] = outcome
        if message:
            result['message'] = message
        if outcome == 'advisory_findings':
            result['finding_count'] = finding_count
            print(f'ADVISORY FINDINGS ({finding_count}) - {reports.name}/bandit-all.json')
        elif outcome == 'passed':
            print(f'PASS (0) - {reports.name}/bandit-all.log')
        else:
            result['exit_code'] = 127
            print(f'SCANNER ERROR ({rc}) - {reports.name}/bandit-all.log')
            return 127
        return rc

    def record(name, ok, message, required=True):
        results.append({'check': name, 'required': required, 'exit_code': 0 if ok else 1, 'message': message})
        print(f'{name}: {message}')

    def finish():
        passed = all(r['exit_code'] == 0 for r in results if r['required'])
        (reports / 'summary.json').write_text(json.dumps({'passed': passed, 'checks': results}, indent=2), encoding='utf-8')
        print(f'\n{"VALIDATION PASSED" if passed else "VALIDATION FAILED"}. Reports: {reports}')
        return 0 if passed else 1

    def container(image, source, target, entry):
        return ['docker', 'run', '--rm', '--mount', f'type=bind,source={source},target={target},readonly',
                '--workdir', target, '--entrypoint', entry, image]

    def gitleaks(name, flags):
        # Git ownership checks inside Docker need an explicit safe.directory for this read-only mount.
        cmd = container(GIT_IMAGE, ROOT, '/repo', 'gitleaks')
        cmd[3:3] = ['--network', 'none', '-e', 'GIT_CONFIG_COUNT=1', '-e', 'GIT_CONFIG_KEY_0=safe.directory',
                    '-e', 'GIT_CONFIG_VALUE_0=/repo']
        return run(name, cmd + ['git', *flags, '--no-banner', '--redact=100', '--report-format=json',
                               '--report-path=-', '/repo'], stdout_report=name + '.json')

    if run('docker', ['docker', 'info', '--format', '{{.OSType}}']) != 0:
        return finish()
    if (reports / 'docker.log').read_text(encoding='utf-8', errors='replace').strip() != 'linux':
        record('docker-platform', False, 'Docker must use Linux containers.')
        return finish()
    if args.mode != 'test':
        if not (ROOT / '.git').is_dir():
            record('repository', False, 'Use a normal Git checkout (not a linked worktree).')
            return finish()
        gitleaks('gitleaks-staged', ['--staged', '--pre-commit'])
        if args.mode == 'staged':
            return finish()
        try:
            if args.require_clean and git('status', '--porcelain', '--untracked-files=normal'):
                raise ValueError('Commit intended changes and ignore generated files before push/CI.')
            untracked = git('ls-files', '--others', '--exclude-standard', '--', 'app', 'tests')
            if untracked:
                raise ValueError('Stage newly created app/tests files before full validation; untracked files would escape the diff.')
            base = git('rev-parse', '--verify', args.base + '^{commit}') if args.base else git('merge-base', 'HEAD', args.target)
            if not re.fullmatch(r'[0-9a-f]{40,64}', base):
                raise ValueError('Cannot resolve the comparison commit.')
            if args.base and git('merge-base', base, 'HEAD') != base:
                raise ValueError('Explicit baseline is not an ancestor of HEAD.')
            changes = {}
            paths = git('diff', '--no-ext-diff', '--no-textconv', '--no-renames', '--name-only', '-z', '--diff-filter=ACMRT', base, '--', 'app').split('\0')
            for path in paths:
                if path.endswith('.py'):
                    changes[path] = added_lines(git('diff', '--no-ext-diff', '--no-textconv', '--no-renames', '--unified=0', base, '--', path))
            (reports / 'baseline.txt').write_text(f'comparison={base}\nHEAD={git("rev-parse", "HEAD")}\n', encoding='utf-8')
        except (subprocess.CalledProcessError, ValueError) as exc:
            record('comparison', False, str(exc))
            return finish()
        if base != git('rev-parse', 'HEAD'):
            gitleaks('gitleaks-commits', [f'--log-opts={base}..HEAD'])
        else:
            record('gitleaks-commits', True, 'No commits after comparison base.')
        gitleaks('gitleaks-unstaged', ['--pre-commit'])
        # Medium+ severity and confidence is the proposed gate; full report is retained separately.
        run('bandit', [PYTHON, '-m', 'bandit', '-r', 'app', '-ll', '-ii', '-f', 'json', '-o', str(reports / 'bandit.json')])
        run_bandit_advisory()
        if (ROOT / 'requirements.txt').is_file():
            run('pip-audit', [PYTHON, '-m', 'pip_audit', '-r', 'requirements.txt', '--strict', '--format', 'json', '--output', str(reports / 'pip-audit.json')])
        else:
            record('pip-audit', False, 'requirements.txt not found; configure approved runtime manifest.')
        # Only app/ is mounted, not .env or Git history. Registry rules are downloaded; no login/metrics.
        run('semgrep', container(SEM_IMAGE, ROOT / 'app', '/src', 'semgrep') +
            ['scan', '--config', 'p/python', '--config', 'p/owasp-top-ten', '--metrics=off', '--disable-version-check',
             '--strict', '--error', '--json', '--timeout', str(SEMGREP_RULE_TIMEOUT_SECONDS),
             '--exclude', '**/__pycache__/**', '/src'], stdout_report='semgrep.json')
        run('radon-cc', [str(Path(PYTHON).parent / ('radon.exe' if os.name == 'nt' else 'radon')), 'cc', 'app', '-j'], required=False, stdout_report='radon-complexity.json')
        run('radon-mi', [str(Path(PYTHON).parent / ('radon.exe' if os.name == 'nt' else 'radon')), 'mi', 'app', '-j'], required=False, stdout_report='radon-maintainability.json')

    # No stale report can be used to pass a failed run; keep previous output in dated archives.
    for name in ('coverage.xml', 'coverage.json'):
        old = ROOT / name
        if old.exists():
            shutil.move(str(old), str(reports / ('previous-' + name)))
    # Run in a disposable source snapshot without the developer's real .env or Git credentials.
    # Relative coverage paths refer to identical app/ source paths in the repository.
    try:
        with tempfile.TemporaryDirectory(prefix='thermalai-unit-') as tmp:
            workspace = Path(tmp)
            for folder in ('app', 'tests'):
                source = ROOT / folder
                if not source.is_dir():
                    raise ValueError(f'Missing test source directory: {folder}')
                if source.is_symlink() or any(p.is_symlink() for p in source.rglob('*')):
                    raise ValueError(f'Symlink in {folder}; review snapshot safety before running tests.')
                shutil.copytree(source, workspace / folder, ignore=shutil.ignore_patterns(
                    '__pycache__', '*.pyc', '.pytest_cache', '.env', '.env.*', '.git', 'security-reports'))
            for config in ('pytest.ini', 'pyproject.toml', 'setup.cfg'):
                source = ROOT / config
                if source.is_file():
                    if source.is_symlink():
                        raise ValueError(f'Symlinked test configuration: {config}')
                    shutil.copy2(source, workspace / config)
            # This dedicated coverage config deliberately includes all app/ code and both branch and line data.
            shutil.copy2(ROOT / 'scripts' / 'coverage-security.ini', workspace / '.coveragerc')
            # Build a reusable test-only image from the exact checked-in dependency manifest.
            # The build context contains only the reviewed manifest and dedicated Dockerfile.
            # No application .env, source checkout, host credentials or deployment containers are mounted.
            manifest = ROOT / 'requirements.txt'
            dockerfile = ROOT / 'scripts' / 'Dockerfile.security-test'
            digest = hashlib.sha256(manifest.read_bytes() + b'\0' + dockerfile.read_bytes()).hexdigest()[:20]
            image = 'thermalai-security-test:' + digest
            probe = subprocess.run(['docker', 'image', 'inspect', image], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, check=False, timeout=60)
            if probe.returncode != 0:
                with tempfile.TemporaryDirectory(prefix='thermalai-test-image-') as build:
                    build_dir = Path(build)
                    shutil.copy2(manifest, build_dir / 'requirements.txt')
                    shutil.copy2(dockerfile, build_dir / 'Dockerfile')
                    if run('test-image-build', ['docker', 'build', '-t', image, str(build_dir)]) != 0:
                        return finish()
            else:
                record('test-image-build', True, 'Reusing test image ' + image)
            command = ['docker', 'run', '--rm', '--network', 'none', '--cap-drop', 'ALL',
                       '--security-opt', 'no-new-privileges', '--workdir', '/work',
                       '--mount', f'type=bind,source={workspace},target=/work']
            if os.name != 'nt' and hasattr(os, 'getuid'):
                command += ['--user', f'{os.getuid()}:{os.getgid()}']
            for key, value in test_environment().items():
                command += ['--env', f'{key}={value}']
            command += [image, 'python', '-m', 'pytest', '-p', 'pytest_cov.plugin',
                        '-o', 'addopts=', 'tests', '--cov', '--cov-config=.coveragerc', '--cov-branch',
                        '--cov-report=term-missing', '--cov-report=xml:coverage.xml',
                        '--cov-report=json:coverage.json', '--cov-report=html:htmlcov', '--junitxml=pytest.xml']
            test_rc = run('pytest', command)
            for name in ('coverage.xml', 'coverage.json', 'pytest.xml'):
                generated = workspace / name
                if generated.is_file():
                    if name != 'pytest.xml':
                        shutil.copy2(generated, ROOT / name)
                    shutil.copy2(generated, reports / name)
            if (workspace / 'htmlcov').is_dir():
                shutil.copytree(workspace / 'htmlcov', reports / 'htmlcov')
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        record('test-isolation', False, str(exc))
        return finish()
    if test_rc != 0:
        record('coverage-verification', False, 'Tests failed; coverage is diagnostic only.')
    elif not all((ROOT / name).is_file() for name in ('coverage.xml', 'coverage.json')):
        record('coverage-verification', False, 'Fresh coverage reports missing.')
    elif args.mode == 'full':
        try:
            data = json.loads((ROOT / 'coverage.json').read_text(encoding='utf-8'))
            summary = changed_coverage(data, changes)
            (reports / 'changed-coverage.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
            pct = summary['coverage_percent']
            record('changed-coverage', summary['passed'], 'N/A (no changed executable Python code)' if pct is None else f'{pct:.2f}% combined; {summary["line_percent"]}% lines (minimum 80%)')
            # Companion human-readable line report, not the authoritative branch-aware gate.
            run('diff-cover', [str(Path(PYTHON).parent / ('diff-cover.exe' if os.name == 'nt' else 'diff-cover')),
                               'coverage.xml', f'--compare-branch={base}', '--include', 'app/*.py',
                               'app/**/*.py', '--branch-coverage',
                               f'--html-report={reports / "diff-coverage.html"}'], required=False)
        except (ValueError, KeyError, OSError) as exc:
            record('changed-coverage', False, str(exc))
    return finish()


if __name__ == '__main__':
    raise SystemExit(main())
