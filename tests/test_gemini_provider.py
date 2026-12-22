"""Tests for the Gemini (Antigravity `agy` CLI) provider across claude_cli, security_audit and panel."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import claude_cli  # noqa: E402
import panel_runs  # noqa: E402
import security_audit as audit  # noqa: E402
from tests.test_panel import make_public  # noqa: E402


def _ndjson(*events):
    return '\n'.join(json.dumps(ev) for ev in events) + '\n'


class AgyCliTest(unittest.TestCase):
    def setUp(self):
        claude_cli.quota.reset()
        claude_cli.set_provider('claude')
        claude_cli.usage.phases.clear()
        claude_cli.usage.label = 'C'

    def tearDown(self):
        claude_cli.quota.reset()
        claude_cli.set_provider('claude')

    def test_run_agy_uses_stream_json_read_only_settings_and_strips_api_keys(self):
        stdout = _ndjson(
            {'event': 'init', 'init': {'model': 'gemini-4-neon-high'}},
            {'event': 'result', 'result': {
                'status': 'SUCCESS',
                'response': '{"findings": []}\n',
                'duration_seconds': 2.5,
                'usage': {
                    'input_tokens': 1000,
                    'cache_read_tokens': 400,
                    'output_tokens': 50,
                    'thinking_tokens': 25,
                },
            }},
        )
        fake_env = {
            'PATH': '/usr/bin',
            'GEMINI_API_KEY': 'secret',
            'GOOGLE_API_KEY': 'secret2',
            'GOOGLE_GENAI_USE_VERTEXAI': 'true',
            'GOOGLE_CLOUD_PROJECT': 'proj',
            'ANTHROPIC_API_KEY': 'secret3',
        }
        with mock.patch.dict(os.environ, fake_env, clear=True), \
             mock.patch.object(claude_cli, 'find_cli_binary', return_value='/usr/bin/agy'), \
             mock.patch.object(subprocess, 'run',
                               return_value=subprocess.CompletedProcess([], 0, stdout, '')) as run:
            text = claude_cli._run_agy('analise este código', Path('/tmp'), 'gemini-4-neon-high',
                                       'REGRAS', allow_tools=True)

        self.assertEqual(text, '{"findings": []}\n')
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[0], '/usr/bin/agy')
        self.assertIn('--input-format', cmd)
        self.assertIn('--output-format', cmd)
        settings = json.loads(cmd[cmd.index('--settings') + 1])
        self.assertEqual(settings['agentMode'], '')
        self.assertEqual(settings['toolPermission'], 'request-review')
        self.assertEqual(settings['permissions']['allow'], ['read_file(*)'])
        self.assertIn('command(*)', settings['permissions']['deny'])
        self.assertIn('write_file(*)', settings['permissions']['deny'])

        sent = json.loads(run.call_args[1]['input'])
        self.assertEqual(sent['event'], 'user')
        self.assertIn('REGRAS', sent['message']['content'])
        self.assertIn('analise este código', sent['message']['content'])

        child_env = run.call_args[1]['env']
        for key in ('GEMINI_API_KEY', 'GOOGLE_API_KEY', 'GOOGLE_GENAI_USE_VERTEXAI',
                    'GOOGLE_CLOUD_PROJECT', 'ANTHROPIC_API_KEY'):
            self.assertNotIn(key, child_env)

        phase = claude_cli.usage.as_dict()['C']
        self.assertEqual(phase['calls'], 1)
        self.assertEqual(phase['input_tokens'], 1000)
        self.assertEqual(phase['cache_read_tokens'], 400)
        self.assertEqual(phase['output_tokens'], 75)
        self.assertIn('gemini-4-neon-high', phase['models'])

    def test_run_agy_denies_all_tools_when_tools_disallowed(self):
        stdout = _ndjson({'event': 'result', 'result': {
            'status': 'SUCCESS', 'response': 'ok', 'duration_seconds': 0.5, 'usage': {},
        }})
        with mock.patch.object(claude_cli, 'find_cli_binary', return_value='/usr/bin/agy'), \
             mock.patch.object(subprocess, 'run',
                               return_value=subprocess.CompletedProcess([], 0, stdout, '')) as run:
            claude_cli._run_agy('p', Path('/tmp'), 'gemini-4-neon-high', '', allow_tools=False)
        cmd = run.call_args[0][0]
        settings = json.loads(cmd[cmd.index('--settings') + 1])
        self.assertNotIn('allow', settings['permissions'])
        self.assertIn('read_file(*)', settings['permissions']['deny'])
        self.assertIn('command(*)', settings['permissions']['deny'])

    def test_run_agy_raises_error_from_result_envelope(self):
        stdout = _ndjson({'event': 'result', 'result': {
            'status': 'ERROR', 'response': '', 'error': 'model quota exhausted',
        }})
        with mock.patch.object(claude_cli, 'find_cli_binary', return_value='/usr/bin/agy'), \
             mock.patch.object(subprocess, 'run',
                               return_value=subprocess.CompletedProcess([], 1, stdout, '')):
            with self.assertRaises(RuntimeError) as ctx:
                claude_cli._run_agy('p', Path('/tmp'), 'gemini-4-neon-high', '', allow_tools=True)
        self.assertIn('model quota exhausted', str(ctx.exception))

    def test_call_claude_routes_to_agy_with_fallback_and_quota_detection(self):
        claude_cli.set_provider('gemini')
        with mock.patch.object(claude_cli, '_run_agy',
                               side_effect=[RuntimeError('transient'), 'ok-fallback']) as run:
            out = claude_cli.call_claude('p', '.', 'gemini-4-neon-high', 'gemini-4-carbon-high')
        self.assertEqual(out, 'ok-fallback')
        self.assertEqual(run.call_count, 2)
        self.assertFalse(claude_cli.quota.exhausted)

        with mock.patch.object(claude_cli, '_run_agy',
                               side_effect=RuntimeError('model quota exhausted')):
            with self.assertRaises(claude_cli.QuotaExhausted):
                claude_cli.call_claude('p', '.', 'gemini-4-neon-high', 'gemini-4-carbon-high')
        self.assertTrue(claude_cli.quota.exhausted)


class PanelProviderTest(unittest.TestCase):
    def test_validate_and_build_argv_for_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            public, _ = make_public(tmp)

            default_opts = panel_runs.validate({'plugin': 'blocks/demo'}, public)
            self.assertEqual(default_opts['provider'], 'claude')
            self.assertNotIn('--provider', panel_runs.build_argv(default_opts))

            gemini_opts = panel_runs.validate({'plugin': 'blocks/demo', 'provider': 'gemini'}, public)
            self.assertEqual(gemini_opts['provider'], 'gemini')
            argv = panel_runs.build_argv(gemini_opts)
            idx = argv.index('--provider')
            self.assertEqual(argv[idx + 1], 'gemini')

            with self.assertRaises(panel_runs.ValidationError):
                panel_runs.validate({'plugin': 'blocks/demo', 'provider': 'other'}, public)

    def test_resume_preserves_gemini_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            public, _ = make_public(tmp)
            runs_dir = Path(tmp) / 'runs'
            opts = panel_runs.validate({'plugin': 'blocks/demo', 'provider': 'gemini'}, public)
            run = panel_runs.enqueue(opts, runs_dir)
            run['status'] = 'inconclusive'
            panel_runs.write_run(run, runs_dir)

            resumed = panel_runs.resume(run['id'], public, runs_dir)
            self.assertEqual(resumed['options']['provider'], 'gemini')
            self.assertIn('--provider', resumed['argv'])
            self.assertIn('gemini', resumed['argv'])


class ReportProviderTest(unittest.TestCase):
    def test_render_report_shows_provider_when_present(self):
        ctx = {
            'franken': 'block_demo',
            'version': {'release': '1.0', 'version': '2026122100'},
            'inventory': {
                'files_scanned': 2, 'lines_scanned': 30, 'entry_points': [],
                'external_ws': [], 'has_privacy': True, 'has_backup': True,
                'has_access': True, 'has_thirdparty': False,
                'tests_dir_files': 0, 'phpunit_tests': 0, 'behat_features': 0,
            },
            'confirmed': [], 'refuted': [], 'unverified': [], 'phpstan': [],
            'libs': [], 'grade': 'A+', 'grade_reason': 'sem achados',
            'security_grade': 'A+', 'scope_note': '', 'focus': 'all',
            'out_of_focus': [], 'narrative': {},
            'provider': 'gemini', 'model': 'gemini-4-neon-high',
        }
        md = audit.render_report(ctx)
        self.assertIn('- IA: Gemini (`gemini-4-neon-high`)', md)


class PreCommitGeminiCliTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parent.parent / 'phpcs-ai-call.py'
        spec = importlib.util.spec_from_file_location('phpcs_ai_call', path)
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def test_run_gemini_cli_strips_api_keys_and_denies_all_tools(self):
        stdout = _ndjson(
            {'event': 'init', 'init': {'model': 'gemini-4-neon-high'}},
            {'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'OK\n'}},
        )
        fake_env = {
            'PATH': '/usr/bin',
            'GEMINI_API_KEY': 'k1',
            'GOOGLE_API_KEY': 'k2',
            'GOOGLE_GENAI_USE_VERTEXAI': 'true',
            'GOOGLE_CLOUD_PROJECT': 'p',
            'ANTHROPIC_API_KEY': 'k3',
        }
        with mock.patch.dict(os.environ, fake_env, clear=True), \
             mock.patch.object(self.mod, '_find_agy_binary', return_value='/usr/bin/agy'), \
             mock.patch.object(subprocess, 'run',
                               return_value=subprocess.CompletedProcess([], 0, stdout, '')) as run:
            out = self.mod._run_gemini_cli('gemini-4-neon-high', 'diff aqui')

        self.assertEqual(out, 'OK')
        cmd = run.call_args[0][0]
        settings = json.loads(cmd[cmd.index('--settings') + 1])
        self.assertEqual(settings['agentMode'], '')
        self.assertIn('read_file(*)', settings['permissions']['deny'])
        self.assertIn('command(*)', settings['permissions']['deny'])
        child_env = run.call_args[1]['env']
        for key in ('GEMINI_API_KEY', 'GOOGLE_API_KEY', 'GOOGLE_GENAI_USE_VERTEXAI',
                    'GOOGLE_CLOUD_PROJECT', 'ANTHROPIC_API_KEY'):
            self.assertNotIn(key, child_env)

    def test_call_gemini_cli_falls_back_on_primary_failure(self):
        with mock.patch.object(self.mod, '_run_gemini_cli',
                               side_effect=[RuntimeError('boom'), 'OK-fallback']) as run:
            out = self.mod.call_gemini_cli('gemini-4-neon-high', 'gemini-4-carbon-high', 'p')
        self.assertEqual(out, 'OK-fallback')
        self.assertEqual(run.call_count, 2)


if __name__ == '__main__':
    unittest.main()

