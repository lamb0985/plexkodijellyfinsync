import importlib.util
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "app/scripts/flask-webhook.py"
spec = importlib.util.spec_from_file_location("pkjsync_web_test", SOURCE)
web = importlib.util.module_from_spec(spec)
spec.loader.exec_module(web)


class QueueTests(unittest.TestCase):
    def test_webhooks_during_a_run_coalesce_into_one_follow_up(self):
        started = threading.Event()
        release = threading.Event()
        calls = []

        def run(command, columns):
            calls.append((command, columns))
            if len(calls) == 1:
                started.set()
                self.assertTrue(release.wait(5))
            return 0

        with tempfile.TemporaryDirectory() as directory, \
             patch.object(web, "SYNC_REQUEST_FILE", Path(directory) / "pending"), \
             patch.object(web, "run_command_logged", side_effect=run):
            web.queue_sync()
            self.assertTrue(started.wait(5))
            web.queue_sync()
            web.queue_sync()
            release.set()
            web.sync_worker.join(5)
            self.assertEqual(len(calls), 2)
            self.assertTrue(all("--wait-lock" in command for command, _ in calls))
            self.assertFalse(web.SYNC_REQUEST_FILE.exists())

    def test_health_endpoint_works_with_optional_auth_enabled(self):
        with patch.object(web, "FLASK_WEBUI_AUTH", True):
            response = web.app.test_client().get("/healthz")
        self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
