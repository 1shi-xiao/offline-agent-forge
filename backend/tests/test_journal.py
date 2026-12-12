import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from inner_harness.errors import BackendError
from inner_harness.journal import Journal


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def test_single_writer_lock_is_exclusive(self):
        first = Journal(self.root, "s1")
        self.addCleanup(first.close)
        with self.assertRaises(BackendError):
            Journal(self.root, "s1")

    def test_reopen_replays_sequence_and_unicode_messages(self):
        journal = Journal(self.root, "s1")
        journal.append("message", {"message": {"role": "user", "content": "中文"}})
        journal.close()
        reopened = Journal(self.root, "s1")
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.messages()[0]["content"], "中文")
        self.assertEqual(reopened.append("note", {})["seq"], 2)
        self.assertEqual(reopened.events(after=1)[0]["seq"], 2)

    def test_partial_last_record_is_saved_and_recovered(self):
        journal = Journal(self.root, "s1")
        journal.append("message", {"message": {"role": "user", "content": "完整"}})
        journal.close()
        with (self.root / "events.jsonl").open("ab") as output:
            output.write(b'{"seq":2,"broken"')
        reopened = Journal(self.root, "s1")
        self.addCleanup(reopened.close)
        self.assertEqual(len(reopened.messages()), 1)
        self.assertTrue(list(self.root.glob("events-tail-*.bin")))
        self.assertEqual(reopened.events()[-1]["type"], "journal.tail_recovered")

    def test_corrupt_complete_record_is_not_silently_discarded(self):
        (self.root / "events.jsonl").write_bytes(b'{not-json}\n')
        with self.assertRaises(BackendError):
            Journal(self.root, "s1")

    def test_wrong_session_or_nonmonotonic_sequence_is_rejected(self):
        (self.root / "events.jsonl").write_text(json.dumps({"seq":4,"sessionId":"other","type":"note","data":{}})+"\n",encoding="utf-8")
        with self.assertRaises(BackendError):
            Journal(self.root, "s1")

    def test_append_refuses_total_capacity_before_writing_record(self):
        journal = Journal(self.root, "s1")
        self.addCleanup(journal.close)
        journal.append("note", {"first":True})
        before = journal.path.read_bytes()
        with patch("inner_harness.journal.MAX_JOURNAL_BYTES", len(before) + 10, create=True):
            with self.assertRaises(BackendError):
                journal.append("note", {"second":True})
        self.assertEqual(journal.path.read_bytes(), before)

    def test_uncertain_fsync_failure_blocks_further_appends_until_reopen(self):
        journal = Journal(self.root, "s1")
        self.addCleanup(journal.close)
        with patch("inner_harness.journal.os.fsync", side_effect=OSError("Injected sync failure")):
            with self.assertRaises((OSError, BackendError)):
                journal.append("note", {"first": True})
        with self.assertRaises(BackendError):
            journal.append("note", {"second": True})
        journal.close()
        reopened = Journal(self.root, "s1")
        self.addCleanup(reopened.close)
        self.assertEqual([e["seq"] for e in reopened.events()], [1])
        self.assertEqual(reopened.append("note", {})["seq"], 2)
