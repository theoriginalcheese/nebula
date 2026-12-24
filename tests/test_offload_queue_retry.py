"""Queue scheduling only: no files, network, worker thread, or real sleeps."""
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from obsauto.offload import Offloader


class QueueRetryTest(unittest.TestCase):
    def test_file_failure_yields_but_share_outage_pauses(self):
        for share_up in (True, False):
            with self.subTest(share_up=share_up):
                off = Offloader.__new__(Offloader)  # no application state I/O
                off._queue = [{"path": p} for p in ("bad", "good")]
                off._lock = threading.Lock()
                off._stop = False
                off._wake = Mock()
                off._last_root_up = share_up
                off._root_is_up = Mock(return_value=share_up)
                off._save_queue = Mock()
                off._mark_success = off._notify = Mock()
                attempts = []

                def process(item, attempts=attempts):
                    attempts.append(item["path"])
                    self.assertLessEqual(len(attempts), 2, "retry without backoff")
                    return item["path"] == "good"

                def stop_at_backoff(timeout, off=off):
                    self.assertGreater(timeout, 0)
                    off._stop = True
                    return True

                off._process = process
                off._wake.wait.side_effect = stop_at_backoff
                off._run()
                off._wake.wait.assert_called_once()
                self.assertEqual(attempts, ["bad", "good"] if share_up else ["bad"])
                self.assertEqual([i["path"] for i in off._queue],
                                 ["bad"] if share_up else ["bad", "good"])


if __name__ == "__main__":
    unittest.main()
