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


if __name__ == "__main__":
    unittest.main()
