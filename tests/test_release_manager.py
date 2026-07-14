import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_manager


class ReleaseStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / "releases").mkdir()
        (self.root / "shared" / "reports").mkdir(parents=True)
        (self.root / "shared" / "cache").mkdir()

    def release(self, name):
        path = self.root / "releases" / name
        path.mkdir()
        (path / "reports").symlink_to(self.root / "shared" / "reports")
        (path / ".cache").symlink_to(self.root / "shared" / "cache")
        return path

    def state(self):
        return json.loads((self.root / "state.json").read_text())

    def test_activate_keeps_previous_until_real_run_succeeds(self):
        old = self.release("old")
        new = self.release("new")
        (self.root / "current").symlink_to(old)

        release_manager.activate(self.root, new)

        self.assertEqual((self.root / "current").resolve(), new)
        self.assertEqual(self.state()["previous"], str(old))
        self.assertEqual(self.state()["pending"], str(new))
        self.assertTrue(old.exists())

    def test_success_deletes_only_recorded_previous_release(self):
        old = self.release("old")
        new = self.release("new")
        keep = self.release("unrelated")
        (self.root / "current").symlink_to(new)
        (self.root / "state.json").write_text(json.dumps({
            "current": str(new), "previous": str(old), "pending": str(new)
        }))

        release_manager.finalize(self.root, success=True)

        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertTrue(keep.exists())
        self.assertIsNone(self.state()["previous"])
        self.assertIsNone(self.state()["pending"])

    def test_failure_rolls_back_and_deletes_failed_release(self):
        old = self.release("old")
        failed = self.release("failed")
        (self.root / "current").symlink_to(failed)
        (self.root / "state.json").write_text(json.dumps({
            "current": str(failed), "previous": str(old), "pending": str(failed)
        }))

        release_manager.finalize(self.root, success=False)

        self.assertEqual((self.root / "current").resolve(), old)
        self.assertFalse(failed.exists())
        self.assertEqual(self.state()["current"], str(old))

    def test_old_release_cannot_confirm_new_pending_release(self):
        old = self.release("old")
        new = self.release("new")
        (self.root / "current").symlink_to(new)
        (self.root / "state.json").write_text(json.dumps({
            "current": str(new), "previous": str(old), "pending": str(new)
        }))

        release_manager.finalize(self.root, success=True, executed_release=old)

        self.assertTrue(old.exists())
        self.assertEqual(self.state()["pending"], str(new))

    def test_refuses_to_delete_path_outside_releases(self):
        outside = self.root / "do-not-delete"
        outside.mkdir()
        new = self.release("new")
        (self.root / "current").symlink_to(new)
        (self.root / "state.json").write_text(json.dumps({
            "current": str(new), "previous": str(outside), "pending": str(new)
        }))

        with self.assertRaises(ValueError):
            release_manager.finalize(self.root, success=True)
        self.assertTrue(outside.exists())

    @mock.patch.object(release_manager, "request_opus_review")
    def test_review_failure_aborts_before_activation(self, review):
        review.side_effect = RuntimeError("review unavailable")
        with self.assertRaises(RuntimeError):
            release_manager.require_opus_approval("summary")

    def test_pending_release_blocks_another_update(self):
        new = self.release("new")
        (self.root / "state.json").write_text(json.dumps({"pending": str(new)}))
        with self.assertRaises(RuntimeError):
            release_manager.require_no_pending(self.root)

    def test_recovers_activation_intent_after_interrupted_switch(self):
        old = self.release("old")
        new = self.release("new")
        (self.root / "current").symlink_to(old)
        (self.root / "state.json").write_text(json.dumps({
            "current": str(old), "previous": str(old), "pending": str(new),
            "phase": "activating", "cleanup": None
        }))
        release_manager.recover(self.root)
        self.assertEqual((self.root / "current").resolve(), new)
        self.assertEqual(self.state()["phase"], "pending")

    def test_recovers_recorded_cleanup(self):
        old = self.release("old")
        new = self.release("new")
        (self.root / "current").symlink_to(new)
        (self.root / "state.json").write_text(json.dumps({
            "current": str(new), "previous": None, "pending": None,
            "phase": "stable", "cleanup": str(old)
        }))
        release_manager.recover(self.root)
        self.assertFalse(old.exists())
        self.assertIsNone(self.state()["cleanup"])

    def test_recovers_rollback_after_current_was_switched(self):
        old = self.release("old")
        failed = self.release("failed")
        (self.root / "current").symlink_to(old)
        (self.root / "state.json").write_text(json.dumps({
            "current": str(failed), "previous": str(old), "pending": str(failed),
            "phase": "rolling_back", "cleanup": str(failed)
        }))
        release_manager.recover(self.root)
        self.assertEqual((self.root / "current").resolve(), old)
        self.assertFalse(failed.exists())
        self.assertEqual(self.state()["phase"], "stable")

    @mock.patch.object(release_manager, "_run")
    def test_failed_release_build_leaves_no_final_release(self, run):
        candidate = self.root / "candidate"
        candidate.mkdir()
        (candidate / "requirements.txt").write_text("")
        run.side_effect = RuntimeError("install failed")
        final = self.root / "releases" / "abc"

        with self.assertRaises(RuntimeError):
            release_manager.build_release(candidate, final, self.root)

        self.assertFalse(final.exists())
        self.assertFalse(any((self.root / "releases").iterdir()))

    @mock.patch.object(release_manager, "_run")
    def test_candidate_environment_installs_pytest_explicitly(self, run):
        candidate = self.root / "candidate"
        candidate.mkdir()
        release_manager.prepare_candidate_environment(candidate)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertTrue(any(command[-1] == "pytest" for command in commands))

    @mock.patch.object(release_manager, "_run")
    def test_runtime_release_does_not_install_or_run_pytest(self, run):
        candidate = self.root / "candidate"
        candidate.mkdir()
        (candidate / "requirements.txt").write_text("")
        final = self.root / "releases" / "runtime"

        release_manager.build_release(candidate, final, self.root)

        commands = [" ".join(call.args[0]) for call in run.call_args_list]
        self.assertFalse(any("pytest" in command for command in commands))
        self.assertTrue((final / ".verified").is_file())


if __name__ == "__main__":
    unittest.main()
