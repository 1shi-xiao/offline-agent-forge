import hashlib
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from demo import run_demo
from run import load_token


class IntegrationTests(unittest.TestCase):
    def test_real_http_model_tool_roundtrip_two_turns_and_download(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.dict(os.environ, {'INNER_MODEL_API_KEY': 'synthetic-secret-not-real'}):
                result = run_demo(Path(directory), sys.executable, word=False)
            self.assertTrue(result['passed'])
            self.assertEqual(result['modelKind'], 'deterministic-http-fixture; not actual Qwen')
            self.assertEqual(result['modelRequests'], 4)
            self.assertEqual(result['toolCalls'], 2)
            self.assertTrue(result['allToolResultsSuccessful'])
            self.assertEqual(result['artifact']['sha256'], hashlib.sha256('第一轮中文\n第二轮修改\n'.encode('utf-8')).hexdigest())
            self.assertEqual(result['artifact']['downloadedBytes'], result['artifact']['bytes'])
            self.assertEqual(result['states'], ['completed', 'completed'])
            self.assertTrue(result['historyPreserved'])
            # Capability names may legitimately contain "restricted-token";
            # credential values must never be returned in the public report.
            self.assertNotIn('synthetic-secret-not-real', json.dumps(result))
            self.assertNotIn('apiKey', result)

    def test_token_created_once_private_and_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '.private' / 'backend-token'
            token = load_token(path)
            self.assertGreaterEqual(len(token), 40)
            self.assertEqual(load_token(path), token)
            self.assertEqual(path.read_text(encoding='ascii').strip(), token)
            path.write_text('bad\n', encoding='ascii')
            with self.assertRaises(ValueError):
                load_token(path)

    def test_token_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'existing-credential'
            target.write_text('X' * 43, encoding='ascii')
            link = Path(directory) / 'credential-link'
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest('Host does not allow symlink creation')
            with self.assertRaises(ValueError):
                load_token(link)
            self.assertEqual(target.read_text(encoding='ascii'), 'X' * 43)


if __name__ == '__main__':
    unittest.main()
