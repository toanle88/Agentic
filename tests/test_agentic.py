"""Offline tests: no GitHub or Codex credentials needed."""
import datetime
import json
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tests  # noqa: F401  # Import bootstraps legacy test-module aliases.
from agentic_runner import cli as agentic
from agentic_runner import execution as agentic_execution
from agentic_runner.sandbox import sandbox_command
from agentic_runner import workflow as agentic_workflow
from agentic_runner.execution_providers import _read_provider_result
from agentic_runner.execution_providers import (
    MAX_PROVIDER_MESSAGE_CHARS,
    _extract_provider_message,
)
from agentic_runner.output import strip_ansi
from agentic_runner.review import (
    MAX_REVIEW_HISTORY_BYTES,
    MAX_REVIEW_HISTORY_FIELD,
    load_review_history,
)
from agentic_runner.telemetry import record_operation, record_usage, record_workflow_outcome


def sh(*args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)


def summary_stage_lines(rendered):
    return [
        re.sub(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] ", "", line)
        for line in rendered.splitlines()
        if line.startswith(('[DEVELOPER]', '[TESTS]', '[INVESTIGATOR]', '[REVIEW]'))
        or re.match(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] \[(?:DEVELOPER|TESTS|INVESTIGATOR|REVIEW)\]", line)
    ]




class PureTests(unittest.TestCase):
    def test_quick_mode_never_skips_high_risk_investigation(self):
        low = agentic.Issue(1, 'Fix a typo', 'Correct the spelling in the README.')
        high = agentic.Issue(2, 'Rotate credentials', 'Update the API token handling.')
        self.assertEqual(agentic_workflow.investigation_policy(low, 'quick'), (False, 'low'))
        required, risk = agentic_workflow.investigation_policy(high, 'quick')
        self.assertTrue(required)
        self.assertEqual(risk, 'high')
        self.assertEqual(agentic_workflow.investigation_policy(low, 'strict')[0], True)
    def test_relative_worktree_paths_require_both_wsl_and_windows_git(self):
        with (patch.object(agentic, 'installed_git_version',
                           side_effect=[(2, 48, 0), (2, 48, 0)]),
              patch.object(agentic.shutil, 'which', return_value='git.exe'),
              patch.object(agentic.os, 'name', 'posix'),
              patch.dict(agentic.os.environ, {'WSL_DISTRO_NAME': 'Ubuntu'})):
            self.assertTrue(agentic.relative_worktree_paths_supported())

        with (patch.object(agentic, 'installed_git_version',
                           side_effect=[(2, 48, 0), (2, 47, 0)]),
              patch.object(agentic.shutil, 'which', return_value='git.exe'),
              patch.object(agentic.os, 'name', 'posix'),
              patch.dict(agentic.os.environ, {'WSL_DISTRO_NAME': 'Ubuntu'})):
            self.assertFalse(agentic.relative_worktree_paths_supported())


    def test_run_summary_uses_ascii_on_legacy_console_encoding(self):
        class LegacyConsole(io.StringIO):
            encoding = 'cp1252'

        output = LegacyConsole()
        run = agentic.Run(1, 'agent/issue-1-test', Path('C:/agentic-worktree'))
        with patch.object(agentic.sys, 'stdout', output):
            agentic.print_run_summary(run, 'APPROVED', 'continue')
        self.assertIn('-' * 72, output.getvalue())
        self.assertNotIn('─', output.getvalue())

    def test_approved_run_summary_aggregates_telemetry_without_ansi(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            record_usage(
                folder, 'developer',
                {'prompt_tokens': 150, 'completion_tokens': 50, 'estimated_cost_usd': 0.02},
                invocation={'name': 'developer-001', 'stage': 'developer'},
            )
            record_usage(
                folder, 'developer',
                {'prompt_tokens': 50, 'completion_tokens': 20, 'estimated_cost_usd': 0.01},
                invocation={'name': 'developer-002', 'stage': 'developer'},
            )
            record_usage(
                folder, 'reviewer',
                {'prompt_tokens': 10, 'completion_tokens': 20},
                invocation={'name': 'review-001', 'stage': 'reviewer'},
            )
            record_usage(
                folder, 'investigator',
                {'prompt_tokens': 5, 'completion_tokens': 2, 'estimated_cost_usd': 0.001},
                invocation={'name': 'investigation-001', 'stage': 'investigator', 'duration_seconds': 12},
            )
            record_usage(
                folder, 'investigator',
                {'prompt_tokens': 4, 'completion_tokens': 1, 'estimated_cost_usd': 0.001},
                invocation={'name': 'investigation-002', 'stage': 'investigator', 'duration_seconds': 8},
            )
            operations = [
                ('developer', '00:00:00', '00:01:00', 60),
                ('developer', '00:01:00', '00:02:00', 60),
                ('tests', '00:02:00', '00:02:30', 30),
                ('tests', '00:02:30', '00:03:00', 30),
                ('reviewer', '00:03:00', '00:03:45', 45),
            ]
            for index, (role, started, finished, duration) in enumerate(operations, 1):
                record_operation(
                    folder, role, f'{role}-{index}',
                    started_at=f'2026-01-01T{started}.000+00:00',
                    finished_at=f'2026-01-01T{finished}.000+00:00',
                    duration_seconds=duration,
                )
            record_workflow_outcome(
                folder, approved=True, attempts=2, first_pass=False, review_findings=3,
            )
            output = io.StringIO()
            run = agentic.Run(1, 'agent/issue-1-test', Path('/tmp/worktree'))
            with patch.object(agentic.sys, 'stdout', output):
                agentic.print_run_summary(run, 'APPROVED', 'continue', logs_path=folder)

        rendered = output.getvalue()
        self.assertIn('[SUMMARY] Total: 312 tokens', rendered)
        self.assertIn('Prompt/input: 219 tokens', rendered)
        self.assertIn('Completion/output: 93 tokens', rendered)
        self.assertIn('Cost: $0.0320', rendered)
        self.assertIn('[SUMMARY] Duration: 3m 45s', rendered)
        self.assertEqual(summary_stage_lines(rendered), [
            '[DEVELOPER]    Runs:  2 | Tokens: 270 | Time: 2m 0s',
            '[TESTS]        Runs:  2 | Tokens:   0 | Time: 1m 0s',
            '[INVESTIGATOR] Runs:  2 | Tokens:  12 | Time:   20s',
            '[REVIEW]       Runs:  1 | Tokens:  30 | Time:   45s | Findings: 3',
        ])
        self.assertIn('[RETRY] Attempts: 2 | Retries: 1', rendered)
        self.assertIn(f'Logs:     {folder}', rendered)
        self.assertNotIn('\033[', rendered)

    def test_approved_run_summary_shows_unknown_provider_telemetry(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            output = io.StringIO()
            run = agentic.Run(1, 'agent/issue-1-test', Path('/tmp/worktree'))
            with patch.object(agentic.sys, 'stdout', output):
                agentic.print_run_summary(run, 'APPROVED', 'continue', logs_path=folder)

        rendered = output.getvalue()
        self.assertIn('[SUMMARY] Total: unknown', rendered)
        self.assertIn('Prompt/input: unknown', rendered)
        self.assertIn('Cost: unknown', rendered)
        self.assertEqual(summary_stage_lines(rendered), [
            '[DEVELOPER]    Runs:  0 | Tokens: unknown | Time: unknown',
            '[TESTS]        Runs:  0 | Tokens:       0 | Time: unknown',
            '[INVESTIGATOR] Runs:  0 | Tokens: unknown | Time: unknown',
            '[REVIEW]       Runs:  0 | Tokens: unknown | Time: unknown | Findings: unknown',
        ])
        self.assertIn('[RETRY] Attempts: unknown | Retries: unknown', rendered)

    def test_approved_run_summary_colors_generated_sections_on_tty(self):
        class TTYBuffer(io.StringIO):
            def isatty(self):
                return True

        class FixedDateTime(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 1, 1, 12, 0, 0, tzinfo=tz)

        with tempfile.TemporaryDirectory() as temp:
            plain_output = io.StringIO()
            run = agentic.Run(1, 'agent/issue-1-test', Path('/tmp/worktree'))
            with patch('agentic_runner.output.datetime.datetime', FixedDateTime), \
                 patch.dict('os.environ', {'NO_COLOR': '', 'AGENTIC_PLAIN': ''}), \
                 patch.object(agentic.sys, 'stdout', plain_output):
                agentic.print_run_summary(run, 'APPROVED', 'continue', logs_path=Path(temp))

            output = TTYBuffer()
            run = agentic.Run(1, 'agent/issue-1-test', Path('/tmp/worktree'))
            with patch('agentic_runner.output.datetime.datetime', FixedDateTime), \
                 patch.dict('os.environ', {'NO_COLOR': '', 'AGENTIC_PLAIN': ''}), \
                 patch.object(agentic.sys, 'stdout', output):
                agentic.print_run_summary(run, 'APPROVED', 'continue', logs_path=Path(temp))

        rendered = output.getvalue()
        self.assertIn('\033[36m[SUMMARY]\033[0m', rendered)
        self.assertIn('\033[36m[DEVELOPER]\033[0m', rendered)
        self.assertIn('\033[95m[INVESTIGATOR]\033[0m', rendered)
        self.assertIn('\033[35m[REVIEW]\033[0m', rendered)
        self.assertIn('\033[36munknown\033[0m', rendered)
        self.assertEqual(strip_ansi(rendered), plain_output.getvalue())

    def test_approved_run_summary_aligns_different_stage_widths(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for index, total_tokens in enumerate((1_500_000, 1_500_000, 1_671_548), 1):
                record_usage(
                    folder, 'developer', {'total_tokens': total_tokens},
                    invocation={'name': f'developer-{index:03d}', 'stage': 'developer'},
                )
            for index in range(1, 13):
                record_operation(
                    folder, 'tests', f'tests-{index:03d}', duration_seconds=11 if index <= 10 else 12,
                )
            for index, duration in enumerate((172, 173, 173), 1):
                record_operation(
                    folder, 'developer', f'developer-{index:03d}', duration_seconds=duration,
                )
            record_usage(
                folder, 'reviewer', {'total_tokens': 89_366},
                invocation={'name': 'review-001', 'stage': 'reviewer'},
            )
            record_operation(folder, 'reviewer', 'review-001', duration_seconds=54)
            record_workflow_outcome(
                folder, approved=True, attempts=1, first_pass=True, review_findings=1,
            )
            output = io.StringIO()
            run = agentic.Run(1, 'agent/issue-1-test', Path('/tmp/worktree'))
            with patch.object(agentic.sys, 'stdout', output):
                agentic.print_run_summary(run, 'APPROVED', 'continue', logs_path=folder)

        rendered = output.getvalue()
        self.assertEqual(summary_stage_lines(rendered), [
            '[DEVELOPER]    Runs:  3 | Tokens: 4,671,548 | Time:  8m 38s',
            '[TESTS]        Runs: 12 | Tokens:         0 | Time:  2m 14s',
            '[INVESTIGATOR] Runs:  0 | Tokens:   unknown | Time: unknown',
            '[REVIEW]       Runs:  1 | Tokens:    89,366 | Time:     54s | Findings: 1',
        ])


    def test_relative_worktree_configuration_is_not_written_when_unsupported(self):
        with (patch('agentic.relative_worktree_paths_supported', return_value=False),
              patch('agentic.git') as git_mock):
            self.assertFalse(agentic.configure_relative_worktree_paths(Path('/repo')))
        git_mock.assert_not_called()


    def test_existing_worktree_repair_uses_relative_paths_when_supported(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp) / 'repo'
            worktree = repo / 'worktree'
            repo.mkdir()
            (repo / '.git').mkdir()
            worktree.mkdir()
            def fake_git(_repo, *args, **_kwargs):
                if args == ('worktree', 'list', '--porcelain'):
                    return f'worktree {worktree}\n'
                return ''
            with (patch('agentic.relative_worktree_paths_supported', return_value=True),
                  patch('agentic.git', side_effect=fake_git) as git_mock):
                self.assertTrue(agentic.repair_relative_worktree(repo, worktree))
        self.assertEqual(git_mock.call_args_list, [
            call(repo, 'worktree', 'list', '--porcelain'),
            call(repo, 'config', 'worktree.useRelativePaths', 'true'),
            call(repo, 'worktree', 'repair', '--relative-paths', str(worktree)),
        ])


    def test_missing_worktree_repair_is_a_noop(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp) / 'repo'
            repo.mkdir()
            with (patch('agentic.relative_worktree_paths_supported', return_value=True),
                  patch('agentic.git') as git_mock):
                self.assertFalse(agentic.repair_relative_worktree(
                    repo, repo / 'missing-worktree',
                ))
        git_mock.assert_not_called()


    def test_invalid_worktree_repair_is_non_retryable(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp) / 'repo'
            worktree = repo / 'invalid-worktree'
            repo.mkdir()
            (repo / '.git').mkdir()
            worktree.mkdir()
            with patch('agentic.git', return_value=f'worktree {repo}\n'):
                with self.assertRaisesRegex(RuntimeError, 'invalid or not registered.*retries skipped'):
                    agentic.repair_relative_worktree(repo, worktree)


    def test_refresh_base_fetches_remote_branch(self):
        repo = Path('/repo')
        with patch('agentic.git') as git_mock:
            agentic.refresh_base(repo, 'main')
        git_mock.assert_called_once_with(
            repo, 'fetch', '--', 'origin',
            'refs/heads/main:refs/remotes/origin/main',
        )

    def test_refresh_base_rejects_option_like_and_malformed_branches(self):
        repo = Path('/repo')
        invalid = (
            '-c', '--upload-pack=evil', 'bad..name', 'bad name', 'bad.lock',
            '.hidden/main', 'release/.hidden',
        )
        with patch('agentic.git') as git_mock:
            for branch in invalid:
                with self.subTest(branch=branch), self.assertRaises(ValueError):
                    agentic.refresh_base(repo, branch)
        git_mock.assert_not_called()

    def test_refresh_base_preserves_valid_slash_branch_in_explicit_refspec(self):
        repo = Path('/repo')
        with patch('agentic.git') as git_mock:
            agentic.refresh_base(repo, 'release/2026-10')
        git_mock.assert_called_once_with(
            repo, 'fetch', '--', 'origin',
            'refs/heads/release/2026-10:refs/remotes/origin/release/2026-10',
        )


    def test_resume_feedback_loads_latest_failed_review_and_tests(self):
        with tempfile.TemporaryDirectory() as dirname:
            folder = Path(dirname)
            (folder / 'review-schema.json').write_text('{}')
            (folder / 'review-001.json').write_text(json.dumps({
                'approved': False,
                'summary': 'Fix duplicate prevention',
                'findings': ['Use the canonical source key'],
            }))
            (folder / 'tests-001.txt').write_text('go test ./... failed: duplicate row')
            feedback = agentic.load_resume_feedback(folder)
        self.assertIn('Fix duplicate prevention', feedback)
        self.assertIn('Use the canonical source key', feedback)
        self.assertIn('duplicate row', feedback)


    def test_resume_feedback_ignores_approved_review(self):
        with tempfile.TemporaryDirectory() as dirname:
            folder = Path(dirname)
            (folder / 'review-001.json').write_text(json.dumps({
                'approved': True, 'summary': 'Good', 'findings': [],
            }))
            self.assertEqual(agentic.load_resume_feedback(folder), '')


    def test_resume_feedback_reads_only_bounded_log_tails(self):
        with tempfile.TemporaryDirectory() as dirname:
            folder = Path(dirname)
            (folder / 'tests-001.txt').write_text(
                'old output\n' + ('x' * 100_000) + '\nlatest diagnostic',
                encoding='utf-8',
            )
            feedback = agentic.load_resume_feedback(folder)
        self.assertLessEqual(len(feedback), 9_000)
        self.assertIn('latest diagnostic', feedback)
        self.assertNotIn('old output', feedback)


    def test_review_result_parser_accepts_markdown_wrapped_json(self):
        parsed = agentic.parse_review_result(
            'Review result:\n```json\n'
            '{"approved": true, "summary": "Looks good", "findings": []}\n'
            '```'
        )
        self.assertEqual(parsed["approved"], True)
        self.assertEqual(parsed["findings"], [])


    def test_repeated_review_findings_are_reported_without_ids(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            first = {
                'approved': False, 'summary': 'Fix it',
                'findings': ['[BLOCKER] Production wiring is unavailable at cmd/api/runtime.go:82'],
            }
            second = {
                'approved': False, 'summary': 'Still broken',
                'findings': ['BLOCKER — Production wiring is unavailable at cmd/api/runtime.go:119'],
            }
            agentic.record_review_findings(folder, first)
            result = agentic.record_review_findings(folder, second)
            self.assertEqual(result['_finding_analysis'][0]['severity'], 'BLOCKER')
            self.assertEqual(len(result['_repeated_findings']), 1)
            self.assertIn('Recurring review findings', agentic.review_history_feedback(folder))


    def test_review_history_bounds_fields_findings_and_total_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            oversized = {
                'approved': False,
                'findings': [
                    {'requirement': 'same issue ' + ('x' * 10_000)}
                    for _ in range(150)
                ],
            }
            agentic.record_review_findings(folder, oversized)
            history = json.loads((folder / 'review-history.json').read_text())
            self.assertLessEqual(
                (folder / 'review-history.json').stat().st_size,
                MAX_REVIEW_HISTORY_BYTES,
            )
            self.assertLessEqual(len(history[0]['findings']), 100)
            self.assertLessEqual(
                len(history[0]['findings'][0]['requirement']),
                MAX_REVIEW_HISTORY_FIELD,
            )
            self.assertEqual(
                set(history[0]), {'timestamp', 'approved', 'findings'},
            )


    def test_oversized_review_history_keeps_newest_tail_entries(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'review-history.json'
            entries = [
                {
                    'timestamp': f'entry-{index:02d}',
                    'approved': False,
                    'findings': [],
                }
                for index in range(60)
            ]
            path.write_text(
                ('x' * (MAX_REVIEW_HISTORY_BYTES + 1))
                + '\n'.join(json.dumps(entry) for entry in entries),
                encoding='utf-8',
            )

            history = load_review_history(path)

        self.assertEqual(len(history), 50)
        self.assertEqual(
            [entry['timestamp'] for entry in history],
            [f'entry-{index:02d}' for index in range(10, 60)],
        )


    def test_review_history_byte_cap_matches_escaped_unicode_writer(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            finding = {'requirement': 'é' * MAX_REVIEW_HISTORY_FIELD}
            for _ in range(4):
                agentic.record_review_findings(
                    folder, {'approved': False, 'findings': [finding]},
                )

            history_path = folder / 'review-history.json'
            self.assertLessEqual(
                history_path.stat().st_size,
                MAX_REVIEW_HISTORY_BYTES,
            )
            history = json.loads(history_path.read_text())
            self.assertEqual(len(history), 4)


    def test_invalid_review_result_is_marked_as_tooling_error(self):
        with tempfile.TemporaryDirectory() as temp:
            worktree = Path(temp)
            folder = worktree / 'logs'
            folder.mkdir()
            issue = agentic.Issue(19, 'Review', '')
            with (patch.dict(
                      'agentic_workflow._WORKFLOW_IMPLEMENTATIONS',
                      {'_review_diff_context': lambda worktree, base: '<staged_patch>'},
                  ),
                  patch('agentic.run_codex', return_value=(True, 'not json'))):
                verdict = agentic.review(worktree, issue, folder, 'base')
        self.assertTrue(verdict['_tooling_error'])
        self.assertFalse(verdict['approved'])


    def test_review_wrong_json_shape_is_marked_as_tooling_error(self):
        with tempfile.TemporaryDirectory() as temp:
            worktree = Path(temp)
            folder = worktree / 'logs'
            folder.mkdir()
            issue = agentic.Issue(20, 'Review shape', '')
            with (patch.dict(
                      'agentic_workflow._WORKFLOW_IMPLEMENTATIONS',
                      {'_review_diff_context': lambda worktree, base: '<staged_patch>'},
                  ),
                  patch('agentic.run_agent', return_value=(True, json.dumps({
                      'approved': 'yes', 'summary': 'bad', 'findings': [],
                  })))):
                verdict = agentic.review(worktree, issue, folder, 'base')
        self.assertTrue(verdict['_tooling_error'])
        self.assertIn('wrong shape', verdict['summary'])


    def test_review_rejects_empty_rejection_without_blocker(self):
        with tempfile.TemporaryDirectory() as temp:
            worktree = Path(temp)
            folder = worktree / 'logs'
            folder.mkdir()
            issue = agentic.Issue(20, 'Incomplete review', '')
            with (patch.dict(
                      'agentic_workflow._WORKFLOW_IMPLEMENTATIONS',
                      {'_review_diff_context': lambda worktree, base: '<staged_patch>'},
                  ),
                  patch('agentic.run_agent', return_value=(True, json.dumps({
                      'approved': False,
                      'summary': 'I am still inspecting the patch',
                      'findings': [],
                      'skipped': [],
                  })))):
                verdict = agentic.review(worktree, issue, folder, 'base')
        self.assertTrue(verdict['_tooling_error'])
        self.assertIn('without actionable findings', verdict['summary'])


    def test_review_schema_requires_every_declared_property(self):
        self.assertEqual(
            set(agentic.REVIEW_SCHEMA['properties']),
            set(agentic.REVIEW_SCHEMA['required']),
        )


    def test_review_rejects_wrong_skipped_shape(self):
        with tempfile.TemporaryDirectory() as temp:
            worktree = Path(temp)
            folder = worktree / 'logs'
            folder.mkdir()
            issue = agentic.Issue(20, 'Review skipped shape', '')
            with (patch.dict(
                      'agentic_workflow._WORKFLOW_IMPLEMENTATIONS',
                      {'_review_diff_context': lambda worktree, base: '<staged_patch>'},
                  ),
                  patch('agentic.run_agent', return_value=(True, json.dumps({
                      'approved': True, 'summary': 'bad', 'findings': [], 'skipped': 'not a list',
                  })))):
                verdict = agentic.review(worktree, issue, folder, 'base')
        self.assertTrue(verdict['_tooling_error'])
        self.assertIn('wrong shape', verdict['summary'])


    def test_developer_review_action_validation_requires_each_entry(self):
        self.assertIn(
            'missing Evidence',
            agentic.validate_developer_review_actions(
                'Finding: first\nAction: fixed\n', ['first'],
            ),
        )
        self.assertIn(
            'contains 2 findings',
            agentic.validate_developer_review_actions(
                'Finding: first\nAction: fixed\nEvidence: test\n',
                ['first', 'second'],
            ),
        )
        self.assertEqual(
            agentic.validate_developer_review_actions(
                'Finding: first\nAction: fixed\nEvidence: test\n', ['first'],
            ),
            '',
        )


    def test_developer_review_action_validation_accepts_inline_evidence(self):
        report = (
            'Finding: first\n'
            'Action: fixed. Evidence: regression test passes.\n'
        )
        self.assertEqual(
            agentic.validate_developer_review_actions(report, ['first']),
            '',
        )


    def test_issue_investigation_returns_structured_feedback(self):
        with tempfile.TemporaryDirectory() as temp:
            worktree = Path(temp)
            folder = worktree / 'logs'
            folder.mkdir()
            issue = agentic.Issue(21, 'Investigate', 'Confirm the behavior')
            message = json.dumps({
                'summary': 'The issue is actionable',
                'findings': ['The relevant code path exists'],
            })
            def fake_run_agent(*args, **kwargs):
                kwargs['output'].write_text(message)
                return True, message
            with patch('agentic.run_agent', side_effect=fake_run_agent) as run_agent:
                verdict = agentic.investigate_issue(worktree, issue, folder)
            self.assertNotIn('status', verdict)
            self.assertEqual(verdict['findings'], ['The relevant code path exists'])
            self.assertTrue(run_agent.call_args.kwargs['readonly'])
            self.assertEqual(run_agent.call_args.kwargs['log_label'], 'INVESTIGATION')
            prompt = run_agent.call_args.args[1]
            self.assertIn('practical implementation handoff', prompt)
            self.assertIn('What does the repository do today', prompt)
            self.assertIn('focused implementation and regression-test steps', prompt)
            self.assertIn('Do not return a status field', prompt)
            self.assertTrue((folder / 'investigation-001.json').is_file())
            self.assertTrue((folder / 'investigation-schema.json').is_file())
            schema = json.loads((folder / 'investigation-schema.json').read_text())
            self.assertNotIn('status', schema['properties'])
            self.assertEqual(schema['required'], ['summary', 'findings'])


    def test_issue_investigation_invalid_output_is_not_treated_as_reject(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'logs'
            folder.mkdir()
            with patch('agentic.run_agent', return_value=(True, 'not json')):
                verdict = agentic.investigate_issue(
                    Path(temp), agentic.Issue(22, 'Investigate', ''), folder,
                )
        self.assertTrue(verdict['_tooling_error'])
        self.assertIn('invalid', verdict['summary'])

    def test_issue_investigation_persists_bounded_feedback(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'logs'
            folder.mkdir()
            issue = agentic.Issue(22, 'Investigate', '')
            message = json.dumps({
                'summary': 's' * 10_000,
                'findings': ['f' * 5_000 for _ in range(100)],
            })
            with patch('agentic.run_agent', return_value=(True, message)):
                verdict = agentic.investigate_issue(Path(temp), issue, folder)
            stored = json.loads((folder / 'investigation-001.json').read_text())
        self.assertLessEqual(
            len(stored['summary']), agentic_workflow.MAX_INVESTIGATION_SUMMARY_CHARS,
        )
        self.assertLessEqual(
            len(stored['findings']), agentic_workflow.MAX_INVESTIGATION_FINDINGS,
        )
        self.assertTrue(all(
            len(item) <= agentic_workflow.MAX_INVESTIGATION_FINDING_CHARS
            for item in stored['findings']
        ))
        self.assertEqual(verdict, {
            'summary': stored['summary'], 'findings': stored['findings'],
        })


    def test_cached_investigation_is_invalidated_when_issue_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'logs'
            folder.mkdir()
            issue = agentic.Issue(23, 'Original', 'Original body')
            message = json.dumps({'summary': 'Valid', 'findings': []})
            with patch('agentic.run_agent', return_value=(True, message)):
                agentic.investigate_issue(Path(temp), issue, folder)
            self.assertIsNotNone(agentic._latest_investigation(folder, issue))
            changed = agentic.Issue(23, 'Changed', 'Original body')
            self.assertIsNone(agentic._latest_investigation(folder, changed))


    def test_investigation_feedback_does_not_require_confirmation(self):
        with patch('builtins.input') as input_mock:
            self.assertEqual(
                agentic.investigation_feedback({
                    'summary': 'Relevant code found',
                    'findings': ['Add a regression test'],
                }),
                'Independent issue investigation feedback:\n'
                'Summary: Relevant code found\n'
                'Findings:\n'
                '- Add a regression test',
            )
        input_mock.assert_not_called()


    def test_investigation_retry_recomputes_remaining_timeout(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'logs'
            folder.mkdir()
            run = agentic.Run(None, 'agent/issue-24-aabbccdd', Path(temp) / 'worktree')
            issue = agentic.Issue(24, 'Investigate retry', '')
            config = {
                'reviewer_agent': {'provider': 'codex'},
                'investigator_agent': {'provider': 'gemini', 'model': 'fast-readonly'},
                'effective_reviewer_timeout_seconds': 30,
                'effective_investigator_timeout_seconds': 11,
                'sandbox': None,
            }
            results = [
                {'summary': 'Invalid first result', 'findings': [], '_tooling_error': True},
                {'summary': 'Valid retry result', 'findings': []},
            ]
            with (patch('agentic._latest_investigation', return_value=None),
                  patch('agentic._remaining_timeout', side_effect=[17, 4]) as remaining,
                  patch('agentic.investigate_issue', side_effect=results) as investigate):
                verdict = agentic._run_investigation(run, issue, config, folder, deadline=100.0)
        self.assertEqual(verdict['summary'], 'Valid retry result')
        self.assertEqual(remaining.call_args_list, [call(100.0, 11), call(100.0, 11)])
        self.assertEqual([item.kwargs['timeout'] for item in investigate.call_args_list], [17, 4])
        self.assertEqual(
            [item.kwargs['agent'] for item in investigate.call_args_list],
            [{'provider': 'gemini', 'model': 'fast-readonly'}] * 2,
        )


    def test_preflight_rejects_missing_test_dependency(self):
        with tempfile.TemporaryDirectory() as dirname:
            with self.assertRaisesRegex(RuntimeError, 'module.*not installed'):
                agentic.preflight_test_commands(
                    Path(dirname), [[sys.executable, '-m', 'module_that_is_not_installed']]
                )

    def test_preflight_module_probe_receives_restricted_environment(self):
        with tempfile.TemporaryDirectory() as dirname, patch.dict(
            agentic.os.environ,
            {'OPENAI_API_KEY': 'semantic-secret-123456', 'SERVICE_VALUE': 'custom-secret-123456'},
            clear=True,
        ), patch('agentic.command', return_value=CompletedProcess([], 0)) as command:
            agentic.preflight_test_commands(
                Path(dirname), [[sys.executable, '-m', 'unittest']],
                credential_names=['SERVICE_VALUE'],
            )

        environment = command.call_args.kwargs['env']
        self.assertNotIn('OPENAI_API_KEY', environment)
        self.assertNotIn('SERVICE_VALUE', environment)


    def test_preflight_rejects_missing_test_executable(self):
        with tempfile.TemporaryDirectory() as dirname, patch(
            'agentic.shutil.which', return_value=None
        ):
            with self.assertRaisesRegex(RuntimeError, 'unavailable'):
                agentic.preflight_test_commands(Path(dirname), [['missing-test-tool', '--check']])


    def test_workflow_binding_supports_direct_script_execution(self):
        wrapper = agentic.preflight_test_commands
        original_module = wrapper.__module__
        try:
            wrapper.__module__ = '__main__'
            with tempfile.TemporaryDirectory() as dirname:
                agentic._workflow_call(
                    'preflight_test_commands',
                    Path(dirname), [[sys.executable, '-c', 'pass']],
                )
        finally:
            wrapper.__module__ = original_module


    def test_environment_test_failures_are_not_retryable(self):
        self.assertFalse(agentic.retryable_test_failure('No module named pytest'))
        self.assertFalse(agentic.retryable_test_failure(
            'Validation check 1 — unavailable (required command unavailable)'
        ))
        self.assertFalse(agentic.retryable_test_failure('listen tcp: address already in use'))
        self.assertFalse(agentic.retryable_test_failure(
            "error: not a valid path: /tmp/project/worktree"
        ))
        self.assertFalse(agentic.retryable_test_failure(
            "pnpm: Cannot use 'in' operator to search for 'directory' in undefined\n"
            "at runDepsStatusCheck"
        ))
        self.assertFalse(agentic.retryable_test_failure(
            "go: no required module provides package example.test/missing"
        ))
        self.assertTrue(agentic.retryable_test_failure('AssertionError: expected 2, got 3'))

    def test_nested_environment_text_does_not_hide_outer_test_failure(self):
        report = (
            'Validation check 1 — passed\n'
            'Validation check 2 — failed\n\n'
            '$ <configured test command: 3 argv values>\n'
            'Validation check 1 — unavailable (required command unavailable)\n'
            'F401 imported but unused\n'
        )
        self.assertTrue(agentic.retryable_test_failure(report))
        self.assertFalse(agentic.retryable_test_failure(
            'Validation check 1 — passed\n\n'
            'Validation check 2 — unavailable (required command unavailable)\n\n'
            '$ <configured test command: 1 argv values>\n'
            'nested fixture text: required command unavailable\n'
        ))

    def test_dependency_setup_project_failures_are_retryable(self):
        report = (
            'Validation check 1 — unavailable (dependency setup command failed)\n'
            'Dependency preparation was not completed.\n'
            '[ERR_PNPM_MISSING_TARBALL_INTEGRITY] lockfile entries failed verification'
        )
        self.assertTrue(agentic.retryable_test_failure(report))

    def test_dependency_setup_environment_failures_remain_blocked(self):
        report = (
            'Validation check 1 — unavailable (dependency setup command failed)\n'
            'Dependency preparation was not completed.\n'
            'unable to open database file'
        )
        self.assertFalse(agentic.retryable_test_failure(report))


    def test_test_failure_fingerprint_ignores_runtime_metadata(self):
        first = (
            "[2026-10-29 13:50:19] Ran 835 tests in 53.395s\n"
            "AssertionError: expected 2, got 3\n"
            "Started (PID 1234)\n"
        )
        second = (
            "[2026-10-29 13:51:07] Ran 835 tests in 44.609s\n"
            "AssertionError: expected 2, got 3\n"
            "Started (PID 5678)\n"
        )
        different = second.replace('expected 2, got 3', 'expected 2, got 4')
        self.assertEqual(
            agentic.test_failure_fingerprint(first),
            agentic.test_failure_fingerprint(second),
        )
        self.assertNotEqual(
            agentic.test_failure_fingerprint(first),
            agentic.test_failure_fingerprint(different),
        )
    def test_review_summary_is_compact_and_actionable(self):
        from io import StringIO
        with patch('sys.stdout', new_callable=StringIO) as out:
            agentic.print_review_summary({
                'approved': False,
                'summary': 'Reject: missing recovery behavior',
                'findings': ['Add restart coverage', 'Persist failure audit'],
                'skipped': ['Browser check unavailable'],
            })
        output = out.getvalue()
        self.assertIn('[REVIEW] REJECTED', output)
        self.assertIn('missing recovery behavior', output)
        self.assertIn('Persist failure audit', output)
        self.assertIn('Skipped validation: 1', output)
        self.assertIn('Browser check unavailable', output)
        self.assertNotIn('"approved": false', output)


    def test_codex_config_overrides_are_added_to_cli(self):
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            output = root / 'message.txt'

            def fake_stream(argv, cwd, **kwargs):
                Path(argv[argv.index('--output-last-message') + 1]).write_text('done')
                return CompletedProcess(argv, 0, stdout='')

            with patch('agentic_execution.streamed_command', side_effect=fake_stream) as streamed:
                ok, message = agentic.run_codex(
                    root, 'prompt', output=output,
                    model='gpt-5.6-luna', reasoning_effort='max', timeout=7,
                )
            self.assertTrue(ok)
            self.assertEqual(message, 'done')
            argv = streamed.call_args.args[0]
            self.assertIn('--model', argv)
            self.assertIn('gpt-5.6-luna', argv)
            self.assertIn('model_reasoning_effort="max"', argv)
            self.assertEqual(streamed.call_args.kwargs['timeout'], 7)

    def test_codex_provider_message_persistence_has_a_total_output_bound(self):
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            output = root / 'message.txt'
            oversized = 'x' * (MAX_PROVIDER_MESSAGE_CHARS + 1_000)

            def fake_stream(argv, cwd, **kwargs):
                Path(argv[argv.index('--output-last-message') + 1]).write_text(
                    oversized, encoding='utf-8',
                )
                return CompletedProcess(argv, 0, stdout='')

            with patch('agentic_execution.streamed_command', side_effect=fake_stream):
                ok, message = agentic.run_codex(root, 'prompt', output=output)

            self.assertTrue(ok)
            self.assertLessEqual(len(message), MAX_PROVIDER_MESSAGE_CHARS)
            self.assertIn('provider_message_truncated', message)
            self.assertEqual(output.read_text(encoding='utf-8'), message)

    def test_codex_schema_is_staged_with_provider_output(self):
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            output = root / 'message.txt'
            schema = root / 'review-schema.json'
            schema.write_text('{"type": "object"}', encoding='utf-8')

            def fake_stream(argv, cwd, **kwargs):
                output_path = Path(argv[argv.index('--output-last-message') + 1])
                schema_path = Path(argv[argv.index('--output-schema') + 1])
                self.assertNotEqual(output_path.parent, output.parent)
                self.assertEqual(output_path.parent, schema_path.parent)
                self.assertEqual(schema_path.read_text(encoding='utf-8'), schema.read_text(encoding='utf-8'))
                output_path.write_text('done', encoding='utf-8')
                return CompletedProcess(argv, 0, stdout='')

            with patch('agentic_execution.streamed_command', side_effect=fake_stream):
                ok, message = agentic.run_codex(
                    root, 'prompt', output=output, schema=schema,
                )
            self.assertTrue(ok)
            self.assertEqual(message, 'done')


    def test_codex_provider_output_is_staged_until_redaction_completes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / 'message.txt'
            output.write_text('previous complete message', encoding='utf-8')

            def interrupted_stream(argv, cwd, **kwargs):
                provider_output = Path(argv[argv.index('--output-last-message') + 1])
                self.assertNotEqual(provider_output, output)
                self.assertNotEqual(provider_output.parent, output.parent)
                provider_output.write_text('partial unredacted provider output', encoding='utf-8')
                raise KeyboardInterrupt

            with patch('agentic_execution.streamed_command', side_effect=interrupted_stream):
                with self.assertRaises(KeyboardInterrupt):
                    agentic.run_codex(root, 'prompt', output=output)

            self.assertEqual(output.read_text(encoding='utf-8'), 'previous complete message')
            self.assertEqual(list(root.glob('.*.provider.tmp')), [])

    def test_provider_result_reader_rejects_links_and_oversized_results(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'result.txt').write_text('safe', encoding='utf-8')
            self.assertEqual(_read_provider_result(root, 'result.txt'), 'safe')

            (root / 'result.txt').write_text('x' * (4 * 1024 * 1024 + 1), encoding='utf-8')
            self.assertIsNone(_read_provider_result(root, 'result.txt'))

            if hasattr(os, 'symlink'):
                target = root / 'outside.txt'
                target.write_text('not permitted', encoding='utf-8')
                result = root / 'result.txt'
                result.unlink()
                try:
                    result.symlink_to(target)
                except (OSError, NotImplementedError):
                    pass
                else:
                    self.assertIsNone(_read_provider_result(root, 'result.txt'))


    def test_cli_provider_uses_headless_structured_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / 'developer-001.txt'

            def fake_stream(argv, cwd, **kwargs):
                kwargs['log_file'].with_suffix('.jsonl').write_text(
                    json.dumps({'type': 'result', 'response': 'finished'}) + '\n'
                )
                return CompletedProcess(argv, 0, stdout='')

            with patch('agentic_execution.streamed_command', side_effect=fake_stream) as streamed:
                ok, message = agentic.run_cli_provider(
                    root, 'prompt', output=output, provider='gemini', model='gemini-3-pro-preview',
                    permission_policy={'run_checks': False},
                )
            self.assertTrue(ok)
            self.assertEqual(message, 'finished')
            argv = streamed.call_args.args[0]
            self.assertEqual(argv[:2], ['gemini', '-p'])
            self.assertIn('--output-format', argv)
            self.assertIn('stream-json', argv)
            self.assertIn('--approval-mode', argv)
            self.assertIn('auto_edit', argv)


    def test_cli_provider_modes_are_restricted_for_reviewers(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def fake_stream(argv, cwd, **kwargs):
                if kwargs.get('codex_json'):
                    kwargs['log_file'].with_suffix('.jsonl').write_text(
                        json.dumps({'type': 'message', 'content': 'done'}) + '\n'
                    )
                return CompletedProcess(argv, 0, stdout='done')

            with patch('agentic_execution.streamed_command', side_effect=fake_stream) as streamed:
                agentic.run_cli_provider(
                    root, 'review', output=root / 'claude-review.txt',
                    provider='claude', readonly=True, model='claude-sonnet',
                )
                claude_review = streamed.call_args.args[0]
                agentic.run_cli_provider(
                    root, 'implement', output=root / 'claude-dev.txt',
                    provider='claude', readonly=False, model='claude-sonnet',
                )
                claude_developer = streamed.call_args.args[0]
                agentic.run_cli_provider(
                    root, 'review', output=root / 'copilot-review.txt',
                    provider='copilot', readonly=True, model='gpt-5.6-luna',
                )
                copilot_review = streamed.call_args.args[0]
                agentic.run_cli_provider(
                    root, 'implement', output=root / 'copilot-dev.txt',
                    provider='copilot', readonly=False, model='gpt-5.6-luna',
                )
                copilot_developer = streamed.call_args.args[0]

            self.assertIn('--permission-mode', claude_review)
            self.assertIn('dontAsk', claude_review)
            self.assertNotIn('plan', claude_review)
            self.assertNotIn('--dangerously-skip-permissions', claude_review)
            self.assertIn('--permission-mode', claude_developer)
            self.assertIn('dontAsk', claude_developer)
            self.assertNotIn('acceptEdits', claude_developer)
            self.assertNotIn('--dangerously-skip-permissions', claude_developer)
            self.assertIn('--available-tools', copilot_review)
            self.assertEqual(
                copilot_review[copilot_review.index('--available-tools') + 1],
                'view,grep,glob',
            )
            self.assertNotIn('bash', copilot_review)
            self.assertNotIn('--allow-tool', copilot_review)
            self.assertNotIn('--deny-tool', copilot_review)
            self.assertNotIn('--allow-all-tools', copilot_review)
            self.assertIn('--available-tools', copilot_developer)
            self.assertEqual(
                copilot_developer[copilot_developer.index('--available-tools') + 1],
                'view,grep,glob,edit,create',
            )
            self.assertNotIn('bash', copilot_developer)
            self.assertNotIn('--deny-tool', copilot_developer)
            self.assertNotIn('--allow-all-tools', copilot_developer)
            self.assertNotIn('--allow-all-paths', copilot_developer)

    def test_copilot_host_is_scoped_to_provider_environment_and_model_errors_are_clear(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / 'copilot-dev.txt'
            captured = {}

            def fake_stream(argv, cwd, **kwargs):
                captured.update(kwargs)
                return CompletedProcess(argv, 1, stdout='Model "gpt-5.6-luna" is not available')

            with patch.dict(os.environ, {'GH_HOST': 'repository.example.com'}, clear=False), \
                 patch('agentic_execution.streamed_command', side_effect=fake_stream):
                ok, message = agentic.run_cli_provider(
                    root, 'implement', output=output, provider='copilot',
                    model='gpt-5.6-luna', host='copilot.example.com',
                    executable_path='/tmp/copilot',
                )

                self.assertFalse(ok)
                self.assertEqual(os.environ['GH_HOST'], 'repository.example.com')
            self.assertEqual(captured['env']['GH_HOST'], 'repository.example.com')
            self.assertEqual(captured['env']['COPILOT_GH_HOST'], 'copilot.example.com')
            self.assertIn("Copilot model 'gpt-5.6-luna' is unavailable", message)
            self.assertIn("'copilot.example.com'", message)

    def test_copilot_host_does_not_restore_host_environment_when_provider_env_is_empty(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            captured = {}

            def fake_stream(argv, cwd, **kwargs):
                captured.update(kwargs)
                return CompletedProcess(argv, 0, stdout='done')

            with (patch.dict(agentic.os.environ, {'HOST_TOKEN': 'must-not-leak'}, clear=True),
                  patch.object(
                      agentic_execution._providers,
                      'provider_process_environment', return_value={},
                  ),
                  patch('agentic_execution.streamed_command', side_effect=fake_stream)):
                ok, _ = agentic.run_cli_provider(
                    root, 'implement', output=root / 'copilot-dev.txt', provider='copilot',
                    host='copilot.example.com', executable_path='/tmp/copilot',
                )

        self.assertTrue(ok)
        self.assertEqual(captured['env'], {'COPILOT_GH_HOST': 'copilot.example.com'})


    def test_provider_output_parsing_handles_mixed_events_and_copilot_text(self):
        raw = '\n'.join([
            'not json',
            json.dumps({'type': 'assistant', 'content': [{'text': 'part one'}]}),
            json.dumps({'type': 'tool_call', 'name': 'read_file'}),
            json.dumps({'type': 'result', 'result': {'content': [{'text': 'final'}]}}),
        ])
        self.assertEqual(agentic_execution._extract_provider_message(raw, 'claude'), 'final')
        self.assertEqual(agentic_execution._extract_provider_message('copilot output\n', 'copilot'), 'copilot output')
        self.assertIn('Using tool: read_file', agentic_execution._provider_progress(
            json.dumps({'type': 'tool_use', 'tool': {'name': 'read_file'}}), 'gemini'
        ))
        self.assertIn('ERROR:', agentic_execution._provider_progress(
            json.dumps({'type': 'turn.failed', 'message': 'failed'}), 'claude'
        ))

    def test_provider_message_extraction_has_a_total_output_bound(self):
        raw = "\n".join(
            json.dumps({'type': 'assistant', 'content': 'x' * 20_000})
            for _ in range(10)
        )
        message = _extract_provider_message(raw, 'claude')
        self.assertLessEqual(len(message), MAX_PROVIDER_MESSAGE_CHARS)
        self.assertIn('provider_message_truncated', message)

    def test_provider_message_extraction_marks_overflow_after_exact_limit(self):
        raw = "\n".join([
            json.dumps({'type': 'assistant', 'content': 'x' * MAX_PROVIDER_MESSAGE_CHARS}),
            json.dumps({'type': 'assistant', 'content': 'overflow'}),
        ])
        message = _extract_provider_message(raw, 'claude')
        self.assertLessEqual(len(message), MAX_PROVIDER_MESSAGE_CHARS)
        self.assertIn('provider_message_truncated', message)

    def test_cli_provider_bounds_message_after_secret_redaction(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / 'provider.txt'
            expanded = 'x' * (MAX_PROVIDER_MESSAGE_CHARS + 1_000)
            with patch(
                'agentic_execution.cli_provider_command',
                return_value=(['provider'], False),
            ), patch(
                'agentic_runner.execution_providers.redact_secrets',
                return_value=expanded,
            ), patch(
                'agentic_execution.streamed_command',
                return_value=CompletedProcess(['provider'], 0, stdout='raw'),
            ):
                ok, message = agentic.run_cli_provider(
                    root, 'prompt', output=output, provider='gemini',
                )

            self.assertTrue(ok)
            self.assertLessEqual(len(message), MAX_PROVIDER_MESSAGE_CHARS)
            self.assertIn('provider_message_truncated', message)
            self.assertEqual(output.read_text(encoding='utf-8'), message)


    def test_cli_provider_failure_is_returned_and_saved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def fake_stream(argv, cwd, **kwargs):
                return CompletedProcess(argv, 7, stdout='provider failed')

            with patch('agentic_execution.streamed_command', side_effect=fake_stream):
                ok, message = agentic.run_cli_provider(
                    root, 'prompt', output=root / 'developer.txt', provider='copilot'
                )
            self.assertFalse(ok)
            self.assertEqual(message, 'provider failed')
            self.assertEqual((root / 'developer.txt').read_text(), 'provider failed')


    def test_run_agent_dispatches_settings_and_preserves_no_timeout(self):
        root = Path('/tmp/agentic-provider-dispatch-test')
        with (patch('agentic.run_cli_provider', return_value=(True, 'cli')) as cli,
              patch('agentic.run_codex', return_value=(True, 'codex')) as codex,
              patch('agentic.run_openrouter', return_value=(True, 'router')) as router):
            result = agentic.run_agent(
                root, 'prompt', output=root / 'message.txt',
                settings=agentic.AgentSettings(
                    provider='gemini', model='gemini-model',
                    timeout_seconds=None,
                ),
            )
            self.assertEqual(result, (True, 'cli'))
            cli.assert_called_once_with(
                root, 'prompt', output=root / 'message.txt', provider='gemini',
                readonly=False, timeout=None, model='gemini-model',
                api_key_env='GEMINI_API_KEY',
            )

            agentic.run_agent(
                root, 'prompt', output=root / 'message.txt',
                settings={'provider': 'codex', 'model': 'codex-model',
                          'reasoning_effort': 'max', 'timeout_seconds': None},
            )
            codex.assert_called_once_with(
                root, 'prompt', output=root / 'message.txt', readonly=False,
                schema=None, timeout=None, model='codex-model', reasoning_effort='max',
                api_key_env='CODEX_API_KEY',
            )

            agentic.run_agent(
                root, 'prompt', output=root / 'message.txt',
                settings={'provider': 'openrouter', 'model': 'router-model',
                          'api_key_env': 'ROUTER_KEY', 'base_url': 'https://router.test'},
            )
            router.assert_called_once_with(
                root, 'prompt', output=root / 'message.txt', readonly=False,
                schema=None, timeout=None, model='router-model', reasoning_effort=None,
                api_key_env='ROUTER_KEY', base_url='https://router.test',
            )

    def test_run_agent_default_gemini_reviewer_emits_readonly_tool_allowlist(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            captured = {}

            def fake_stream(argv, cwd, **kwargs):
                captured["argv"] = argv
                kwargs["log_file"].with_suffix(".jsonl").write_text(
                    json.dumps({"type": "message", "content": "reviewed"}) + "\n",
                    encoding="utf-8",
                )
                return CompletedProcess(argv, 0, stdout="")

            with patch("agentic_execution.streamed_command", side_effect=fake_stream):
                ok, message = agentic.run_agent(
                    root, "review", output=root / "review.txt",
                    settings={"provider": "gemini"}, readonly=True,
                )

        self.assertTrue(ok)
        self.assertEqual(message, "reviewed")
        self.assertEqual(
            captured["argv"][captured["argv"].index("--allowed-tools") + 1],
            "read_file,list_directory,grep_search",
        )


    def test_run_agent_passes_only_selected_api_key_to_isolated_native_provider(self):
        root = Path('/tmp/agentic-provider-sandbox-auth-test')
        sandbox = {
            'enabled': True, 'image': 'agent-image',
            'pass_env': ['ROLE_KEY', 'OTHER_PROVIDER_KEY'],
        }
        with patch('agentic.run_cli_provider', return_value=(True, 'cli')) as cli:
            result = agentic.run_agent(
                root, 'prompt', output=root / 'message.txt',
                settings=agentic.AgentSettings(
                    provider='claude', auth='api_key', api_key_env='ROLE_KEY',
                ), sandbox=sandbox,
            )
        self.assertEqual(result, (True, 'cli'))
        passed_sandbox = cli.call_args.kwargs['sandbox']
        self.assertEqual(passed_sandbox['pass_env'], ['ROLE_KEY', 'ANTHROPIC_API_KEY'])

    def test_run_agent_does_not_pass_unrelated_native_sandbox_environment(self):
        root = Path('/tmp/agentic-provider-sandbox-unrelated-auth-test')
        sandbox = {
            'enabled': True, 'image': 'agent-image',
            'pass_env': ['OTHER_PROVIDER_KEY'],
        }
        with patch.dict(agentic.os.environ, {'OTHER_PROVIDER_KEY': 'unrelated'}, clear=True), \
             patch('agentic.run_cli_provider', return_value=(True, 'cli')) as cli:
            result = agentic.run_agent(
                root, 'prompt', output=root / 'message.txt',
                settings={'provider': 'claude'}, sandbox=sandbox,
            )
        self.assertEqual(result, (True, 'cli'))
        self.assertEqual(cli.call_args.kwargs['sandbox']['pass_env'], [])

    def test_run_agent_forwards_verbose_only_when_requested(self):
        root = Path('/tmp/agentic-provider-verbose-test')
        with patch('agentic.run_cli_provider', return_value=(True, 'cli')) as cli:
            agentic.run_agent(
                root, 'prompt', output=root / 'message.txt',
                settings={'provider': 'gemini'}, verbose=True,
            )
        self.assertTrue(cli.call_args.kwargs['verbose'])


    def test_native_provider_maps_custom_credential_name_to_cli_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            captured = {}

            def fake_stream(argv, cwd, **kwargs):
                captured.update(kwargs)
                return CompletedProcess(argv, 0, stdout='done')

            with patch.dict(agentic.os.environ, {'ROLE_KEY': 'secret'}, clear=True), \
                 patch('agentic_execution.streamed_command', side_effect=fake_stream):
                ok, message = agentic.run_cli_provider(
                    root, 'prompt', output=root / 'provider.txt',
                    provider='claude', api_key_env='ROLE_KEY',
                )
        self.assertTrue(ok)
        self.assertEqual(message, 'done')
        self.assertEqual(captured['env']['ROLE_KEY'], 'secret')
        self.assertEqual(captured['env']['ANTHROPIC_API_KEY'], 'secret')


    def test_isolated_native_provider_passes_alias_value_as_canonical_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            captured = {}

            def fake_stream(argv, cwd, **kwargs):
                captured.update(kwargs)
                captured['process_argv'] = sandbox_command(
                    argv, cwd, kwargs['sandbox'],
                    pass_env=kwargs['sandbox_pass_env'], env=kwargs['env'],
                )
                return CompletedProcess(argv, 0, stdout='done')

            with (patch.dict(agentic.os.environ, {'ROLE_KEY': 'secret'}, clear=True),
                  patch('agentic_execution.streamed_command', side_effect=fake_stream)):
                ok, message = agentic.run_agent(
                    root, 'prompt', output=root / 'provider.txt',
                    settings=agentic.AgentSettings(
                        provider='claude', auth='api_key', api_key_env='ROLE_KEY',
                    ),
                    sandbox={
                        'enabled': True, 'image': 'agent-image',
                        'pass_env': ['ROLE_KEY'],
                    },
                )

        self.assertTrue(ok)
        self.assertEqual(message, 'done')
        self.assertEqual(captured['sandbox_pass_env'], ['ROLE_KEY', 'ANTHROPIC_API_KEY'])
        self.assertEqual(captured['env']['ROLE_KEY'], 'secret')
        self.assertEqual(captured['env']['ANTHROPIC_API_KEY'], 'secret')
        for name in ('ROLE_KEY', 'ANTHROPIC_API_KEY'):
            env_index = captured['process_argv'].index(name)
            self.assertEqual(captured['process_argv'][env_index - 1], '--env')










    def test_secret_values_are_redacted_from_output(self):
        with patch.dict(agentic.os.environ, {'TEST_API_KEY': 'super-secret-value'}, clear=True):
            value = agentic.redact_secrets(
                'Authorization: Bearer bearer-secret-value\n'
                'api_key=inline-secret-value\n'
                'env=super-secret-value'
            )
        self.assertNotIn('bearer-secret-value', value)
        self.assertNotIn('inline-secret-value', value)
        self.assertNotIn('super-secret-value', value)
        self.assertGreaterEqual(value.count('[REDACTED]'), 3)


    def test_issue_eligibility_depends_only_on_builtin_status(self):
        self.assertTrue(agentic.eligible(agentic.Issue(1, 'Bug', 'hello')))
        self.assertTrue(agentic.eligible(agentic.Issue(2, 'Security task', '', state='OPEN')))
        self.assertFalse(agentic.eligible(agentic.Issue(3, 'Closed', '', state='CLOSED')))


    def test_issue_list_shows_every_open_issue_without_labels(self):
        issues_data = [
            {'number': 30, 'title': 'Feature', 'body': 'build it', 'state': 'OPEN'},
            {'number': 10, 'title': 'Urgent security fix', 'body': 'fix it', 'state': 'OPEN',
             'labels': [{'name': 'security'}], 'blockedBy': True},
            {'number': 20, 'title': 'Another fix', 'body': '', 'state': 'CLOSED'},
            {'number': 40, 'title': 'No labels', 'body': '', 'state': 'OPEN'},
        ]

        def fake_fetch(argv, cwd, **kwargs):
            self.assertIn('--state', argv)
            self.assertEqual(argv[argv.index('--state') + 1], 'open')
            self.assertEqual(argv[argv.index('--json') + 1], 'number,title,body,state')
            return CompletedProcess(argv, 0, stdout=json.dumps(issues_data))

        with patch('agentic.command', side_effect=fake_fetch):
            issues = agentic.fetch_issues(Path('.'), 'owner/repo')
        self.assertEqual([issue.number for issue in issues], [10, 30, 40])
        self.assertTrue(all(issue.state == 'OPEN' for issue in issues))

    def test_github_issue_commands_use_explicit_host(self):
        with patch('agentic.command', return_value=CompletedProcess(
            ['gh'], 0, stdout=json.dumps({'number': 2, 'title': 'Fix', 'body': '', 'state': 'OPEN'})
        )) as command_mock:
            agentic.get_issue(Path('.'), 'owner/repo', 2, 'github.example.com')
        argv = command_mock.call_args.args[0]
        self.assertEqual(argv[:2], ['gh', 'issue'])
        self.assertEqual(command_mock.call_args.kwargs['env']['GH_HOST'], 'github.example.com')


    def test_issue_view_omits_label_fetch(self):
        with patch('agentic.command', return_value=CompletedProcess(
            ['gh'], 0, stdout=json.dumps({'number': 2, 'title': 'Fix', 'body': '', 'state': 'OPEN'})
        )) as call:
            issue = agentic.get_issue(Path('.'), 'owner/repo', 2)
        self.assertEqual(issue.number, 2)
        self.assertEqual(call.call_args.args[0][-1], 'number,title,body,state')


    def test_issue_list_output_does_not_show_score(self):
        from io import StringIO
        with (patch('agentic.discover_runs', return_value=[]),
              patch('sys.stdout', new_callable=StringIO) as out):
            agentic.show_issues(Path('.'), [agentic.Issue(7, 'Simple task', '')])
        self.assertIn('Simple task', out.getvalue())
        self.assertNotIn('score=', out.getvalue())


    def test_runs_and_issue_list_do_not_require_configuration(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            runs_args = agentic.build_parser().parse_args(['--repo', str(repo), '--runs'])
            with patch('agentic.show_runs') as show_runs:
                agentic.execute_locked(runs_args, repo)
            show_runs.assert_called_once_with(repo)

            list_args = agentic.build_parser().parse_args(['--repo', str(repo), '--list'])
            with (patch('agentic.github_metadata', return_value=('owner/repo', 'main')),
                  patch('agentic.fetch_issues', return_value=[]),
                  patch('agentic.show_issues') as show_issues):
                agentic.execute_locked(list_args, repo)
            show_issues.assert_called_once_with(repo, [])


    def test_cli_options(self):
        args = agentic.build_parser().parse_args(['--issue', '42', '--publish'])
        self.assertIsNone(args.command)
        self.assertEqual(args.issue, 42)
        self.assertTrue(args.publish)
        self.assertTrue(agentic.build_parser().parse_args([
            '--issue', '42', '--verbose',
        ]).verbose)
        self.assertTrue(agentic.build_parser().parse_args([
            'cleanup', '--all', '--discard', '--yes',
        ]).discard)
        repair = agentic.build_parser().parse_args(['--pr', '123', '--repair-ci'])
        self.assertEqual(repair.pr_number, 123)
        self.assertTrue(repair.repair_ci)
        clean_repair = agentic.build_parser().parse_args([
            '--pr', '123', '--repair-ci', '--clean',
        ])
        self.assertTrue(clean_repair.clean)
        manual = agentic.build_parser().parse_args([
            '--issue', '42', '--mark-done', '--reason', 'human reviewed',
        ])
        self.assertTrue(manual.mark_done)
        self.assertEqual(manual.reason, 'human reviewed')
        self.assertIsNone(agentic.build_parser().parse_args([
            '--issue', '42', '--mark-done',
        ]).reason)
        self.assertEqual(Path(args.repo), agentic.SCRIPT_DIR)
        self.assertIsNone(args.config)
        self.assertEqual(agentic.build_parser().parse_args(['help']).command, 'help')
        self.assertEqual(agentic.build_parser().parse_args(['shell']).command, 'shell')
        self.assertEqual(agentic.build_parser().parse_args(['dashboard']).command, 'dashboard')
        self.assertEqual(agentic.build_parser().parse_args(['status']).command, 'status')
        self.assertTrue(agentic.build_parser().parse_args(['runs', '--json']).json)
        self.assertEqual(agentic.build_parser().parse_args(['--state-dir', '/tmp/agentic-state']).state_dir, '/tmp/agentic-state')
        self.assertRegex(agentic.__version__, r'^\d+\.\d+\.\d+$')


    def test_no_arguments_open_interactive_shell(self):
        with patch('agentic_shell.run_shell', return_value=0) as run_shell:
            self.assertEqual(agentic.main([]), 0)
        run_shell.assert_called_once_with(
            Path.cwd(), agentic.SCRIPT_DIR / 'agentic.py', None,
            state_dir=agentic.default_state_dir(),
        )


    def test_main_propagates_runner_exit_status(self):
        with patch('agentic.execute', return_value=1) as execute:
            self.assertEqual(agentic.main(['--issue', '42']), 1)
        execute.assert_called_once()

    def test_main_handles_keyboard_interrupt_as_cancellation(self):
        with (
            patch('agentic.execute', side_effect=KeyboardInterrupt),
            patch('agentic.record_diagnostic') as record_diagnostic,
            patch('sys.stderr', new_callable=io.StringIO) as stderr,
        ):
            self.assertEqual(agentic.main(['--issue', '42']), 0)
        self.assertIn('[CANCEL] Cancelled by Ctrl-C', stderr.getvalue())
        record_diagnostic.assert_called_once()
        self.assertEqual(record_diagnostic.call_args.args[0], 'cancelled')

    def test_pr_repair_does_not_fall_into_interactive_shell(self):
        with patch('agentic.execute', return_value=0) as execute:
            self.assertEqual(agentic.main(['--pr', '123', '--repair-ci']), 0)
        execute.assert_called_once()


if __name__ == '__main__':
    unittest.main()
