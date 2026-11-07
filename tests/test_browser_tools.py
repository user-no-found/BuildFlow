"""Real tool registration, override isolation and shared browser cleanup checks."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from buildflow.browser import register_browser, resolve_browser
from buildflow.browser.settings import settings_path, select_settings
from buildflow.contracts import BuildError


class BrowserToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.tools = resolve_browser()
        except BuildError as error:
            raise unittest.SkipTest(f'register real browser dependencies before this integration test: {error}')

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="buildflow-browser '")
        self.addCleanup(temporary.cleanup)
        env = {key: value for key, value in os.environ.items() if not key.startswith('BUILDFLOW_BROWSER_')
               and key not in ('BUILDFLOW_PLAYWRIGHT_PACKAGE', 'BUILDFLOW_CHROMIUM')}
        env['XDG_CONFIG_HOME'] = str(Path(temporary.name) / 'config')
        context = patch.dict(os.environ, env, clear=True)
        context.start()
        self.addCleanup(context.stop)
        self.paths = {'node': str(self.tools.node), 'playwright': str(self.tools.playwright),
                      'chromium': str(self.tools.chromium)}

    def test_registration_and_directory_input_share_one_canonical_package_file(self):
        paths = {**self.paths, 'playwright': str(self.tools.playwright.parent)}
        registered = register_browser(paths)
        self.assertEqual(registered.playwright, self.tools.playwright)
        self.assertEqual(resolve_browser().environment(), registered.environment())
        before = settings_path().read_bytes()
        register_browser()
        self.assertEqual(settings_path().read_bytes(), before)
        self.assertEqual(settings_path().stat().st_mode & 0o777, 0o600)

    def test_invalid_override_never_falls_back_or_overwrites_registration(self):
        register_browser(self.paths)
        before = settings_path().read_bytes()
        with patch.dict(os.environ, {'BUILDFLOW_CHROMIUM': ''}):
            with self.assertRaises(BuildError):
                resolve_browser()
        with self.assertRaises(BuildError):
            register_browser({'chromium': '/bin/false'})
        self.assertEqual(settings_path().read_bytes(), before)

    def test_missing_registration_does_not_install_or_create_configuration(self):
        with self.assertRaises(BuildError) as failure:
            resolve_browser()
        self.assertIn('node 未登记', str(failure.exception))
        self.assertIn(str(settings_path()), str(failure.exception))
        self.assertNotIn('必须是', str(failure.exception))
        self.assertFalse(settings_path().exists())

    def test_malformed_registration_repaired_only_by_complete_explicit_selection(self):
        settings_path().parent.mkdir(parents=True)
        settings_path().write_text('{invalid')
        with self.assertRaises(BuildError):
            resolve_browser({'node': self.paths['node']})
        register_browser(self.paths)
        data = json.loads(settings_path().read_text())
        data['schema'] = True
        settings_path().write_text(json.dumps(data))
        with self.assertRaises(BuildError):
            resolve_browser()

    def test_invalid_path_diagnostic_identifies_its_source(self):
        register_browser(self.paths)
        with self.assertRaises(BuildError) as explicit:
            select_settings({'playwright': 'playwright'})
        self.assertIn('显式覆盖 playwright', str(explicit.exception))
        self.assertIn('非空绝对路径', str(explicit.exception))
        with patch.dict(os.environ, {'BUILDFLOW_PLAYWRIGHT_PACKAGE': ''}):
            with self.assertRaises(BuildError) as inherited:
                select_settings()
        self.assertIn('环境变量 BUILDFLOW_PLAYWRIGHT_PACKAGE', str(inherited.exception))
        self.assertNotIn('未登记', str(inherited.exception))

    def test_xdg_context_requires_its_own_registration(self):
        first = register_browser(self.paths)
        original = settings_path()
        before = original.read_bytes()
        with patch.dict(os.environ, {'XDG_CONFIG_HOME': str(original.parent.parent / 'terminal')}):
            with self.assertRaises(BuildError) as missing:
                resolve_browser()
            self.assertIn(str(settings_path()), str(missing.exception))
            self.assertIn('未登记', str(missing.exception))
            second = register_browser(self.paths)
            self.assertEqual(first.environment(), second.environment())
            self.assertEqual(resolve_browser().environment(), first.environment())
        self.assertEqual(original.read_bytes(), before)

    def test_shared_runtime_opens_isolated_page_and_closes_after_case_failure(self):
        tools = register_browser(self.paths)
        code = """import { pathToFileURL } from 'node:url';
const {withBrowser}=await import(pathToFileURL(process.env.BUILDFLOW_BROWSER_RUNTIME));
let owned;let caught=false;
try { await withBrowser({args:['--no-sandbox']},async browser=>{
 owned=browser;const page=await browser.newPage();await page.setContent('<title>Shared browser fixture</title>');
 if(await page.title()!=='Shared browser fixture')throw Error('wrong fixture');
 throw Error('deliberate case failure');
}); } catch(error) { if(error.message!=='deliberate case failure')throw error;caught=true; }
if(!caught||owned.isConnected())throw Error('owned browser was not closed');
console.log('isolated page and failure cleanup passed');
"""
        result = subprocess.run([str(tools.node), '--input-type=module', '-e', code],
                                env={**os.environ, **tools.environment()}, capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('failure cleanup passed', result.stdout)


if __name__ == '__main__':
    unittest.main(verbosity=2)
