"""Regression for terminal-scoped sudo tickets and owned process groups."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import unittest

from buildflow.platform_process import ProcessTree
from tests import test_interaction_e2e as interaction


SESSION_SUDO = interaction.SUDO.replace(
    '    sys.exit(0 if state.exists() else 1)',
    '''    valid = state.exists() and state.read_text() == str(os.getsid(0))
    if not valid:
        print("synthetic sudo: a password is required", file=sys.stderr)
        sys.exit(1)
    if sys.argv[1:] == ["-n", "-v"]:
        sys.exit(0)
    assert sys.argv[1:3] == ["-n", "--"]
    os.execv(sys.argv[3], sys.argv[3:])'''
).replace('state.write_text("authorized")', 'state.write_text(str(os.getsid(0)))')

ADAPTER = '''from buildflow.contracts import Step
from buildflow.privilege import run_sudo
import sys

def plan(project):
    def privileged(ctx):
        script = "import json,os,sys;from pathlib import Path;Path(sys.argv[1]).write_text(json.dumps(dict(pid=os.getpid(),pgid=os.getpgrp(),sid=os.getsid(0))))"
        run_sudo(ctx, "共享管理员执行", [sys.executable, "-c", script, str(ctx.work / "result.txt")], cwd=project.root)
    return [Step("管理员命令", privileged)]
'''


@unittest.skipUnless(os.name == "posix" and os.geteuid() != 0, "nonroot controlling PTY")
class PrivilegedPTY(unittest.TestCase):
    pty_run = interaction.InteractionBuildTests.pty_run
    events = interaction.InteractionBuildTests.events
    assert_private = interaction.InteractionBuildTests.assert_private

    def setUp(self):
        interaction.InteractionBuildTests.setUp(self)
        (self.root / 'sudo').write_text(SESSION_SUDO)
        (self.root / 'adapter.py').write_text(ADAPTER)

    def test_authorized_command_keeps_ticket_session_and_owns_new_group(self):
        self.pty_run()
        identity = json.loads((self.root / 'output/result.txt').read_text())
        self.assertEqual(identity['sid'], int(self.state.read_text()))
        self.assertEqual(identity['pgid'], identity['pid'])
        self.assertNotEqual(identity['sid'], identity['pid'])
        self.assert_private()

    def test_default_new_session_reproduces_ticket_failure(self):
        adapter = ADAPTER.replace('from buildflow.privilege import run_sudo',
                                  'from buildflow.privilege import require_sudo')
        adapter = adapter.replace(
            'run_sudo(ctx, "共享管理员执行", [sys.executable, "-c", script, str(ctx.work / "result.txt")], cwd=project.root)',
            'require_sudo(ctx, "共享管理员执行"); ctx.runner.run(["sudo", "-n", "--", sys.executable, "-c", script, str(ctx.work / "result.txt")], cwd=project.root)')
        (self.root / 'adapter.py').write_text(adapter)
        text = self.pty_run(expected=1)
        self.assertIn('a password is required', text)
        self.assertFalse((self.root / 'output/result.txt').exists())
        self.assert_private()


@unittest.skipUnless(os.name == "posix", "POSIX process groups")
class SameSessionCancellation(unittest.TestCase):
    def test_cancel_targets_owned_group_and_preserves_calling_session(self):
        tree = ProcessTree(preserve_terminal=True)
        script = ("import json,os,subprocess,sys,time;"
                  "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
                  "print(json.dumps(dict(pid=os.getpid(),pgid=os.getpgrp(),sid=os.getsid(0),child=p.pid)),flush=True);"
                  "time.sleep(60)")
        child = subprocess.Popen([sys.executable, '-c', script], stdout=subprocess.PIPE,
                                 text=True, **tree.options())
        try:
            identity = json.loads(child.stdout.readline())
            self.assertEqual(identity['sid'], os.getsid(0))
            self.assertEqual(identity['pgid'], child.pid)
            self.assertNotEqual(identity['pgid'], os.getpgrp())
            tree.cancel(child)
            child.wait(timeout=5)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                stat = Path(f'/proc/{identity["child"]}/stat')
                if not stat.exists() or stat.read_text().rsplit(") ", 1)[1].startswith('Z'):
                    break
                time.sleep(.05)
            else:
                self.fail('Owned grandchild survived cancellation')
            self.assertEqual(os.getsid(0), identity['sid'])
        finally:
            tree.cancel(child)
            child.wait(timeout=5)
            child.stdout.close()
            tree.close()


if __name__ == '__main__':
    unittest.main()
