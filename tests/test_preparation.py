"""Build preparation uses the locked context before the banner or production."""
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from buildflow.api import build
from buildflow.contracts import Artifact, BuildError, Step

ROOT = Path(__file__).resolve().parents[1]


class RecordingUI:
    def __init__(self):
        self.events = []
        self.writers = set()
        self.closed = 0

    def __call__(self, event):
        self.events.append(event)
        self.writers.add(threading.get_ident())

    def close(self):
        self.closed += 1


class PreparationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="buildflow-preparation-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.ui = RecordingUI()

    def project(self, name="sample", version=None):
        directory = self.root / name
        directory.mkdir()
        data = {"app_id": name, "display_name": "准备回调夹具", "buildflow": {
            "schema": 1, "steps": [{"name": "声明生产步骤", "argv": [
                "{python}", "-c", "from pathlib import Path;Path('product.txt').write_text('declared')"],
                "cwd": "{work}"}],
            "artifacts": [{"path": "{work}/product.txt", "name": "product.txt"}]}}
        if version is not None:
            data["version"] = version
        path = directory / "project.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def run_build(self, project, **options):
        options.setdefault("ui", self.ui)
        with contextlib.redirect_stderr(io.StringIO()):
            return build(project, **options)

    def work(self, project):
        directories = [p for p in (project.parent / ".build").iterdir() if p.is_dir()]
        self.assertEqual(len(directories), 1)
        return directories[0]

    def events(self, work):
        return [json.loads(line) for line in (work / "events.jsonl").read_text().splitlines()]

    def assert_failed_before_production(self, project, error):
        kinds = [event["type"] for event in self.ui.events]
        self.assertEqual(kinds, ["error"])
        self.assertTrue(error.reported)
        self.assertFalse((project.parent / ".build/last-success.json").exists())
        self.assertEqual(list((project.parent / "output").iterdir()), [])
        work = self.work(project)
        self.assertTrue((work / "build.log").is_file())
        self.assertEqual([e["type"] for e in self.events(work)], ["error"])
        self.assertIn(str(work), self.ui.events[0]["message"])
        self.assertEqual(self.ui.closed, 1)

    def test_ready_shared_context_workspace_metadata_and_event_order(self):
        project = self.project()
        order, contexts, selected = [], [], []
        original_metadata = {"origin": "caller", "priority": "caller"}

        def prepare(ctx):
            order.append("prepare")
            contexts.append(ctx)
            self.assertIs(ctx.project, selected[0])
            self.assertTrue((ctx.work / "events.jsonl").is_file())
            self.assertTrue((ctx.work / "build.log").is_file())
            self.assertEqual(ctx.output, project.parent / "output")
            ctx.notice("准备输入")
            with ctx.interaction():
                self.assertNotIn("build_start", [e["type"] for e in self.ui.events])
                (ctx.work / "input.txt").write_text("frozen input")
            ctx.metadata["prepared"] = True
            self.assertEqual(ctx.runner.capture(
                [sys.executable, "-c", "print('PREPARATION_READY')"], cwd=ctx.work).strip(),
                "PREPARATION_READY")

        def produce(ctx):
            order.append("step")
            self.assertIs(ctx, contexts[0])
            self.assertTrue(ctx.metadata["prepared"])
            (ctx.work / "product.txt").write_text((ctx.work / "input.txt").read_text())

        def artifacts(ctx):
            order.append("artifacts")
            self.assertIs(ctx, contexts[0])
            return [Artifact(ctx.work / "product.txt", "prepared.txt")]

        def configure(value):
            order.append("configure")
            selected.append(value)
            return {"prepare": prepare, "steps": [Step("生产", produce)],
                    "artifacts": artifacts, "metadata": {"priority": "configure"}}

        result = self.run_build(project, metadata=original_metadata, configure=configure)
        self.assertEqual(order, ["configure", "prepare", "step", "artifacts"])
        self.assertEqual((result.output / "prepared.txt").read_text(), "frozen input")
        expected = {"origin": "caller", "priority": "configure", "prepared": True}
        self.assertEqual(result.metadata, expected)
        self.assertEqual(json.loads(result.report.read_text())["metadata"], expected)
        self.assertEqual(original_metadata, {"origin": "caller", "priority": "caller"})
        kinds = [event["type"] for event in self.events(result.report.parent)]
        self.assertLess(kinds.index("interaction_end"), kinds.index("build_start"))
        self.assertLess(kinds.index("command_end"), kinds.index("build_start"))
        self.assertLess(kinds.index("build_start"), kinds.index("step_start"))
        self.assertIn("PREPARATION_READY", (result.report.parent / "build.log").read_text())
        self.assertEqual(len(self.ui.writers), 1)
        self.assertNotIn(threading.get_ident(), self.ui.writers)
        self.assertEqual(self.ui.closed, 1)

    def test_version_inputs_persist_reload_then_configure_prepare_banner_steps(self):
        project = self.project(version="1.2.3")
        order, selected = [], []

        class TTY(io.StringIO):
            def isatty(self):
                return True

            def readline(self, *args):
                answer = super().readline(*args)
                order.append("answer:" + answer.strip())
                return answer

        def configure(value):
            order.append("configure")
            selected.append(value)
            self.assertEqual(value.data["version"], "9.8.7-05")
            self.assertEqual(json.loads(project.read_text())["version"], "9.8.7-05")
            return {"prepare": prepare, "steps": [Step("无产物步骤", produce)], "artifacts": []}

        def prepare(ctx):
            order.append("prepare")
            self.assertIs(ctx.project, selected[0])
            self.assertFalse(self.ui.events)

        def produce(ctx):
            order.append("step")
            self.assertEqual(ctx.project.data["version"], "9.8.7-05")

        stderr = TTY()
        with patch("sys.stdin", TTY("2\n9.8.7-05\n")), contextlib.redirect_stderr(stderr):
            result = build(project, configure=configure, ui=self.ui)
        self.assertEqual(order, ["answer:2", "answer:9.8.7-05", "configure", "prepare", "step"])
        self.assertLess(stderr.getvalue().index("构建类型"), stderr.getvalue().index("构建版本"))
        self.assertEqual(self.ui.events[0]["type"], "build_start")
        self.assertEqual(json.loads(result.report.read_text())["version"], "9.8.7-05")

    def test_configure_prepare_precedence_matches_existing_keyword_overrides(self):
        for index, mode in enumerate(("missing", "replace", "disable", "configured-only")):
            with self.subTest(mode=mode):
                project = self.project(str(index))
                caller, configured = Mock(return_value=None), Mock(return_value=None)
                values = {} if mode == "missing" else {
                    "prepare": None if mode == "disable" else configured}
                self.run_build(project, prepare=None if mode == "configured-only" else caller,
                               configure=lambda _: values)
                self.assertEqual(caller.call_count, int(mode == "missing"))
                self.assertEqual(configured.call_count, int(mode in ("replace", "configured-only")))

    def test_omitted_and_explicit_none_preserve_declared_builds(self):
        sequences = []
        for index, options in enumerate(({}, {"prepare": None}, {"configure": lambda _: {"prepare": None}})):
            project = self.project(str(index))
            ui = RecordingUI()
            result = self.run_build(project, ui=ui, **options)
            self.assertEqual((result.output / "product.txt").read_text(), "declared")
            sequences.append([e["type"] for e in self.events(result.report.parent)])
            self.assertEqual(result.metadata, {})
        self.assertTrue(all(sequence == sequences[0] for sequence in sequences))
        self.assertEqual(sequences[0][0], "build_start")

    def test_invalid_callbacks_and_non_none_results_fail_without_production(self):
        cases = [(value, "prepare 必须") for value in (False, 0, "callback", [], {})]
        cases += [(lambda ctx, value=value: value, "必须返回 None")
                  for value in (False, 0, "", [], {})]
        for index, (callback, message) in enumerate(cases):
            for source in ("keyword", "configure"):
                with self.subTest(index=index, source=source):
                    project = self.project(f"{source}-{index}")
                    self.ui = RecordingUI()
                    options = {"prepare": callback} if source == "keyword" else {
                        "configure": lambda _, callback=callback: {"prepare": callback}}
                    artifacts = Mock(return_value=[])
                    with patch("buildflow.api.execute") as execute, \
                         patch("buildflow.api.publication.publish") as publish, \
                         self.assertRaisesRegex(BuildError, message) as caught:
                        self.run_build(project, artifacts=artifacts, **options)
                    execute.assert_not_called()
                    artifacts.assert_not_called()
                    publish.assert_not_called()
                    self.assertEqual(caught.exception.exit_code, 1)
                    self.assert_failed_before_production(project, caught.exception)

    def test_callback_errors_and_cancel_keep_success_and_retry_candidate(self):
        cases = ((RuntimeError("preparation failed"), 1), (BuildError("declined", 27), 27),
                 (KeyboardInterrupt(), 130), (BuildError("EOF", 130), 130))
        for index, (failure, code) in enumerate(cases):
            with self.subTest(failure=type(failure).__name__, code=code):
                project = self.project(str(index), version="1.2.3")
                self.run_build(project, build_version="1.2.4")
                pointer = project.parent / ".build/last-success.json"
                previous = pointer.read_bytes()
                signals = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
                contexts, production = [], Mock()

                def fail(ctx):
                    contexts.append(ctx)
                    raise failure

                self.ui = RecordingUI()
                with patch("buildflow.api.publication.publish") as publish, \
                     self.assertRaises(BuildError) as caught:
                    self.run_build(project, build_version="5.6.7-05", prepare=fail,
                                   steps=[Step("不得生产", production)])
                self.assertEqual(caught.exception.exit_code, code)
                self.assertTrue(caught.exception.reported)
                self.assertIs(caught.exception.__cause__, failure if not isinstance(failure, BuildError) else None)
                production.assert_not_called()
                publish.assert_not_called()
                self.assertEqual([e["type"] for e in self.ui.events], ["error"])
                self.assertEqual(self.events(contexts[0].work)[0]["type"], "error")
                self.assertEqual(pointer.read_bytes(), previous)
                self.assertEqual((project.parent / "output/product.txt").read_text(), "declared")
                self.assertEqual(json.loads(project.read_text())["version"], "5.6.7-05")
                attempt = json.loads((project.parent / ".build/version-attempt.json").read_text())
                self.assertEqual(attempt["version"], "5.6.7-05")
                self.assertEqual({s: signal.getsignal(s) for s in signals}, signals)
                result = self.run_build(project, next_version=True)
                self.assertEqual(json.loads(result.report.read_text())["version"], "5.6.7-05")

    @unittest.skipUnless(os.name == "posix", "POSIX cancellation signals")
    def test_signals_cancel_prepare_and_restore_handlers(self):
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum):
                project = self.project(str(signum))
                self.ui = RecordingUI()
                previous = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}

                def cancel(ctx):
                    for registered, handler in previous.items():
                        self.assertIsNot(signal.getsignal(registered), handler)
                    signal.raise_signal(signum)

                with self.assertRaises(BuildError) as caught:
                    self.run_build(project, prepare=cancel)
                self.assertEqual(caught.exception.exit_code, 130)
                self.assertIsInstance(caught.exception.__cause__, KeyboardInterrupt)
                self.assert_failed_before_production(project, caught.exception)
                self.assertEqual({s: signal.getsignal(s) for s in previous}, previous)
                self.run_build(project)

    def test_project_lock_covers_prepare_and_blocks_duplicate_before_selection(self):
        project = self.project(version="1.2.3")
        marker = project.parent / "duplicate-configured"
        code = """import sys
from pathlib import Path
from buildflow.api import build
from buildflow.contracts import BuildError
try:
    build(sys.argv[1], build_version='9.9.9',
          configure=lambda _: Path(sys.argv[2]).touch())
except BuildError as exc:
    print(exc, file=sys.stderr)
    sys.exit(exc.exit_code)
"""

        def prepare(ctx):
            duplicate = subprocess.run([sys.executable, "-B", "-c", code, str(project), str(marker)],
                env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
                capture_output=True, text=True, timeout=5)
            self.assertEqual(duplicate.returncode, 73, duplicate.stderr)
            self.assertIn("持有锁", duplicate.stderr)
            self.assertFalse(marker.exists())
            self.assertEqual(json.loads(project.read_text())["version"], "1.2.4")

        self.run_build(project, build_version="1.2.4", prepare=prepare)
        self.run_build(project, next_version=True)
        self.assertEqual(json.loads(project.read_text())["version"], "1.2.5")

    def test_configure_still_rejects_unknown_keys_before_preparation(self):
        project = self.project()
        callback = Mock(return_value=None)
        with self.assertRaisesRegex(BuildError, "configure 必须返回"):
            self.run_build(project, prepare=callback, configure=lambda _: {"unexpected": True})
        callback.assert_not_called()
        self.assertFalse(self.ui.events)


if __name__ == "__main__":
    unittest.main(verbosity=2)
