import tempfile
import unittest
from pathlib import Path
from unittest import mock

import notifier


class NotifierTests(unittest.TestCase):
    def test_first_run_seeds_without_notifying_and_subsequent_run_notifies_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"

            initial_issues = [
                {
                    "number": 100,
                    "title": "Existing issue",
                    "html_url": "https://github.com/llvm/llvm-project/issues/100",
                    "user": {"login": "alice"},
                    "assignees": [],
                    "labels": [{"name": "good first issue"}],
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:00:00Z",
                    "body": "Old body",
                }
            ]

            with mock.patch("notifier.fetch_good_first_issues", return_value=(initial_issues, '"etag-1"', {"remaining": "59", "limit": "60"})):
                with mock.patch("notifier.notify_new_issues") as mock_notify:
                    count = notifier.run_check(state_path)
                    self.assertEqual(count, 0)
                    mock_notify.assert_not_called()

            updated_issues = [
                {
                    "number": 101,
                    "title": "New <clang> issue",
                    "html_url": "https://github.com/llvm/llvm-project/issues/101",
                    "user": {"login": "bob"},
                    "assignees": [],
                    "labels": [{"name": "good first issue"}],
                    "created_at": "2026-01-02T00:00:00Z",
                    "updated_at": "2026-01-02T00:00:00Z",
                    "body": "Fix std::vector<int>",
                },
                *initial_issues,
            ]

            with mock.patch("notifier.fetch_good_first_issues", return_value=(updated_issues, '"etag-2"', {"remaining": "58", "limit": "60"})):
                with mock.patch("notifier.was_label_added_recently", return_value=True):
                    with mock.patch("notifier.notify_new_issues") as mock_notify:
                        count = notifier.run_check(state_path)
                        self.assertEqual(count, 1)
                        mock_notify.assert_called_once()
                        self.assertEqual(mock_notify.call_args[0][0][0]["number"], 101)

            # Running again with the same issues should not re-notify
            with mock.patch("notifier.fetch_good_first_issues", return_value=(updated_issues, '"etag-2"', {"remaining": "57", "limit": "60"})):
                with mock.patch("notifier.notify_new_issues") as mock_notify:
                    count = notifier.run_check(state_path)
                    self.assertEqual(count, 0)
                    mock_notify.assert_not_called()

    def test_old_bumped_issue_is_ignored_by_instant_notifier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            notifier.save_state(state_path, {"seen_issues": [100], "stale_digested": [], "etag": '"etag-1"', "initialized": True})

            bumped_issues = [
                {
                    "number": 50,
                    "title": "Months-old bumped issue",
                    "html_url": "https://github.com/llvm/llvm-project/issues/50",
                    "user": {"login": "olduser"},
                    "assignees": [{"login": "inactive_dev"}],
                    "labels": [{"name": "good first issue"}],
                    "created_at": "2025-01-01T00:00:00Z",
                    "updated_at": "2026-12-29T00:00:00Z",
                    "body": "Are you still working on this?",
                }
            ]

            with mock.patch("notifier.fetch_good_first_issues", return_value=(bumped_issues, '"etag-2"', {"remaining": "58", "limit": "60"})):
                with mock.patch("notifier.was_label_added_recently", return_value=False):
                    with mock.patch("notifier.notify_new_issues") as mock_notify:
                        count = notifier.run_check(state_path)
                        self.assertEqual(count, 0)
                        mock_notify.assert_not_called()

            state = notifier.load_state(state_path)
            self.assertIn(50, state["seen_issues"])

    def test_stale_digest_batches_and_tracks_digested_issues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            stale_issues = [
                {
                    "number": i,
                    "title": f"Stale issue {i}",
                    "html_url": f"https://github.com/llvm/llvm-project/issues/{i}",
                    "user": {"login": "author"},
                    "assignees": [{"login": f"dev{i}"}],
                    "labels": [{"name": "good first issue"}],
                    "created_at": "2025-06-01T00:00:00Z",
                    "updated_at": "2025-07-01T00:00:00Z",
                    "body": "Body",
                }
                for i in range(1, 6)
            ]

            with mock.patch("notifier.fetch_stale_assigned_issues", return_value=stale_issues):
                with mock.patch("notifier.notify_stale_digest") as mock_digest:
                    sent = notifier.run_stale_digest(state_path, stale_days=14, limit=3)
                    self.assertEqual(sent, 3)
                    mock_digest.assert_called_once()
                    self.assertEqual([x["number"] for x in mock_digest.call_args[0][0]], [1, 2, 3])

                with mock.patch("notifier.notify_stale_digest") as mock_digest:
                    sent = notifier.run_stale_digest(state_path, stale_days=14, limit=3)
                    self.assertEqual(sent, 2)
                    self.assertEqual([x["number"] for x in mock_digest.call_args[0][0]], [4, 5])


if __name__ == "__main__":
    unittest.main()
