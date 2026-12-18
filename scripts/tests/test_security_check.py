import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('security_check', Path(__file__).resolve().parents[1] / 'security_check.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def data():
    return {'meta': {'branch_coverage': True}, 'files': {'app\\sample.py': {
        'executed_lines': [1, 2, 3, 5], 'missing_lines': [4], 'excluded_lines': [],
        'executed_branches': [[2, 3]], 'missing_branches': [[2, 4]]}}}


class CoverageGateTests(unittest.TestCase):
    def test_hunks_handle_single_deleted_multiple(self):
        self.assertEqual(module.added_lines('@@ -1,2 +1,0 @@\n@@ -4 +3 @@\n@@ -7 +9,3 @@'), {3, 9, 10, 11})

    def test_combined_counts_and_failure(self):
        result = module.changed_coverage(data(), {'app/sample.py': {2, 3, 4, 5}})
        self.assertEqual(result['total_units'], 6)
        self.assertEqual(result['covered_units'], 4)
        self.assertFalse(result['passed'])

    def test_coverage_gate_passes_at_threshold(self):
        d = data()
        d['files']['app\\sample.py']['executed_branches'] = []
        d['files']['app\\sample.py']['missing_branches'] = []
        result = module.changed_coverage(d, {'app/sample.py': {1, 2, 3, 4, 5}})
        self.assertEqual(result['coverage_percent'], 80)
        self.assertTrue(result['passed'])

    def test_missing_file_fails_closed(self):
        with self.assertRaises(ValueError):
            module.changed_coverage(data(), {'app/missing.py': {1}})

    def test_missing_branch_data_fails(self):
        d = data()
        d['meta']['branch_coverage'] = False
        with self.assertRaises(ValueError):
            module.changed_coverage(d, {})

    def test_excluded_changed_lines_fail(self):
        d = data()
        d['files']['app\\sample.py']['excluded_lines'] = [6]
        with self.assertRaises(ValueError):
            module.changed_coverage(d, {'app/sample.py': {6}})

    def test_comment_only_changes_are_not_applicable(self):
        result = module.changed_coverage(data(), {'app/sample.py': {9}})
        self.assertTrue(result['passed'])
        self.assertIsNone(result['coverage_percent'])

    def test_no_changes(self):
        self.assertTrue(module.changed_coverage(data(), {})['passed'])

    def test_test_environment_overrides_services(self):
        env = module.test_environment()
        self.assertEqual(env['DB_HOST'], 'db.invalid')
        self.assertEqual(env['MINIO_ENDPOINT'], 'storage.invalid:9000')
        self.assertEqual(env['EMAIL_ENABLED'], 'false')
        self.assertNotIn('SONAR_TOKEN', env)

    def test_coverage_paths_normalize_docker_and_windows_prefixes(self):
        self.assertEqual(module.normalize_source_path('/work/app/modules/a.py'), 'app/modules/a.py')
        self.assertEqual(module.normalize_source_path(r'C:\work\app\modules\a.py'), 'app/modules/a.py')

    def test_changed_coverage_matches_normalized_absolute_paths(self):
        coverage = data()
        coverage['files'] = {
            '/work/app/sample.py': coverage['files']['app\\sample.py'],
        }
        result = module.changed_coverage(coverage, {'app/sample.py': {1, 2, 3, 4, 5}})
        self.assertEqual(result['line_percent'], 80)

    def test_bandit_findings_are_advisory_not_scanner_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / 'bandit-all.json'
            report.write_text(json.dumps({'results': [{'test_id': 'B110'}]}), encoding='utf-8')

            self.assertEqual(module.classify_bandit_advisories(1, report), ('advisory_findings', 1, None))

    def test_bandit_invalid_report_is_a_scanner_error(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / 'bandit-all.json'
            report.write_text('not json', encoding='utf-8')

            outcome, count, message = module.classify_bandit_advisories(0, report)

            self.assertEqual(outcome, 'scanner_error')
            self.assertEqual(count, 0)
            self.assertIn('Unable to validate', message)

    def test_semgrep_per_rule_timeout_is_bounded(self):
        self.assertGreater(module.SEMGREP_RULE_TIMEOUT_SECONDS, 0)
        self.assertLessEqual(module.SEMGREP_RULE_TIMEOUT_SECONDS, 300)


if __name__ == '__main__':
    unittest.main()
