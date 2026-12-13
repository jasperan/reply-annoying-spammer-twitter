"""Daemon contract of reply.py: config loading, API client, import side effects, the poll loop.

Everything runs against fakes; nothing in this file may reach Twitter.
"""

import contextlib
import inspect
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import tweepy
import yaml

import reply

ROOT = Path(reply.__file__).resolve().parent
OWN = "1"
CONFIG = {
    "API_KEY": "k",
    "API_SECRET": "s",
    "ACCESS_TOKEN": "t",
    "ACCESS_TOKEN_SECRET": "ts",
    "TARGET_USER": "someone",
    "REPLY_MESSAGE": "canned",
}
# Parameter names of the real poll function, captured before any test swaps in a mock.
POLL_SIGNATURE = inspect.signature(reply.respond_to_mentions)


class LoadConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, content):
        path = self.dir / "config.yaml"
        path.write_text(content if isinstance(content, str) else yaml.safe_dump(content))
        return str(path)

    def exit_message(self, path):
        with self.assertRaises(SystemExit) as caught:
            reply.load_config(path)
        return str(caught.exception.code)

    def test_complete_config_is_returned(self):
        self.assertEqual(reply.load_config(self.write(CONFIG)), CONFIG)

    def test_default_path_is_config_yaml_in_the_working_directory(self):
        self.write(CONFIG)
        with contextlib.chdir(self.dir):
            self.assertEqual(reply.load_config(), CONFIG)

    def test_missing_file_exits_naming_it(self):
        path = str(self.dir / "absent.yaml")
        self.assertIn(path, self.exit_message(path))

    def test_each_required_key_is_checked_and_named(self):
        for key in CONFIG:
            with self.subTest(missing=key):
                path = self.write({k: v for k, v in CONFIG.items() if k != key})
                self.assertRegex(self.exit_message(path), rf"\b{key}\b")

    def test_every_missing_key_is_reported_in_one_message(self):
        path = self.write({"API_KEY": "k", "TARGET_USER": "someone"})
        message = self.exit_message(path)
        for key in ("API_SECRET", "ACCESS_TOKEN", "ACCESS_TOKEN_SECRET", "REPLY_MESSAGE"):
            self.assertRegex(message, rf"\b{key}\b")

    def test_empty_file_is_a_config_error_not_a_crash(self):
        message = self.exit_message(self.write(""))
        for key in CONFIG:
            self.assertRegex(message, rf"\b{key}\b")


class BuildApiTests(unittest.TestCase):
    def test_client_signs_requests_with_the_configured_oauth1_credentials(self):
        api = reply.build_api(CONFIG)
        self.assertIsInstance(api, tweepy.API)
        self.assertIsInstance(api.auth, tweepy.OAuth1UserHandler)
        self.assertEqual((api.auth.consumer_key, api.auth.consumer_secret), ("k", "s"))
        self.assertEqual((api.auth.access_token, api.auth.access_token_secret), ("t", "ts"))


class ProcessTests(unittest.TestCase):
    def test_import_needs_no_config_file_and_logs_with_timestamps(self):
        pythonpath = os.pathsep.join(filter(None, [str(ROOT), os.environ.get("PYTHONPATH")]))
        with tempfile.TemporaryDirectory() as empty_dir:
            proc = subprocess.run(
                [sys.executable, "-c", "import reply; reply.logger.info('probe-line')"],
                cwd=empty_dir,
                env={**os.environ, "PYTHONPATH": pythonpath},
                capture_output=True,
                text=True,
                timeout=60,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertRegex(
            proc.stderr,
            r"(?m)^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} INFO probe-line$",
        )

    def test_config_with_credentials_is_gitignored(self):
        ignored = [line.strip() for line in (ROOT / ".gitignore").read_text().splitlines()]
        self.assertIn("config.yaml", ignored)


class StopLoop(BaseException):
    """Ends a main() run; like KeyboardInterrupt it is not an Exception."""


class MainLoopTests(unittest.TestCase):
    def run_main(self, polls):
        """Run main() against fakes. Each item of `polls` is what one poll does: an
        exception instance is raised, anything else is returned. Returns what ended the run."""
        self.api = mock.MagicMock()
        self.api.verify_credentials.return_value = NS(id_str=OWN)
        self.poll = mock.Mock(side_effect=[*polls, StopLoop()])
        self.sleep = mock.Mock()

        def guarded_sleep(seconds):
            # Raised outside main()'s try block, so a regression cannot spin this test forever.
            if self.sleep.call_count > 20:
                raise StopLoop("main() kept looping")

        self.sleep.side_effect = guarded_sleep
        with (
            mock.patch.object(reply, "load_config", return_value=CONFIG),
            mock.patch.object(reply, "build_api", return_value=self.api),
            mock.patch.object(reply, "respond_to_mentions", self.poll),
            mock.patch.object(reply.time, "sleep", self.sleep),
        ):
            try:
                reply.main()
            except BaseException as stopped:
                return stopped
        self.fail("main() returned instead of looping")

    def test_any_exception_is_survived_and_polling_goes_on_every_60_seconds(self):
        stopped = self.run_main(
            [
                tweepy.TweepyException("rate limit"),
                ConnectionError("dns"),
                OSError("connection reset"),
                ValueError("garbled json"),
                None,
            ]
        )
        self.assertIsInstance(stopped, StopLoop)
        self.assertEqual(self.poll.call_count, 6)
        self.assertEqual(self.sleep.call_args_list, [mock.call(60)] * 5)

    def test_poll_errors_are_logged_with_their_text(self):
        with self.assertLogs(reply.logger, "ERROR") as logs:
            self.run_main([RuntimeError("boom")])
        self.assertTrue(any("boom" in line for line in logs.output), logs.output)

    def test_ctrl_c_and_system_exit_stop_the_daemon(self):
        for exc_type in (KeyboardInterrupt, SystemExit):
            with self.subTest(exc_type.__name__):
                stopped = self.run_main([exc_type()])
                self.assertIsInstance(stopped, exc_type)
                self.assertEqual(self.poll.call_count, 1)
                self.assertEqual(self.sleep.call_count, 0)

    def test_target_and_message_come_from_the_config(self):
        self.run_main([None, None])
        self.assertEqual(self.poll.call_count, 3)
        for call in self.poll.call_args_list:
            args = POLL_SIGNATURE.bind(*call.args, **call.kwargs).arguments
            self.assertIs(args["api"], self.api)
            self.assertEqual(args["target_user"], CONFIG["TARGET_USER"])
            self.assertEqual(args["reply_message"], CONFIG["REPLY_MESSAGE"])


if __name__ == "__main__":
    unittest.main()
