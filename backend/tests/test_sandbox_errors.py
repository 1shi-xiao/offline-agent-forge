"""Native failures remain actionable without asking a model to guess Win32 codes."""
import unittest
from pathlib import Path

from inner_harness import sandbox


class SandboxErrorTests(unittest.TestCase):
    def test_owner_mismatch_identifies_validated_workspace(self):
        message = sandbox._native_failure_message(
            {'stage': 'validate_workspace', 'win32Error': 1307}, Path('selected-work'), Path('private-temp'))
        self.assertIn('ERROR_INVALID_OWNER', message)
        self.assertIn('selected-work', message)
        self.assertIn('owner', message.lower())
        self.assertNotIn('buffer', message.lower())

    def test_owner_mismatch_identifies_validated_temp_instead_of_workspace(self):
        message = sandbox._native_failure_message(
            {'stage': 'validate_temp', 'win32Error': 1307}, Path('selected-work'), Path('private-temp'))
        self.assertIn('private-temp', message)
        self.assertIn('temporary', message.lower())

    def test_old_runner_path_stage_does_not_guess_which_directory_failed(self):
        message = sandbox._native_failure_message(
            {'stage': 'validate_paths', 'win32Error': 1307}, Path('selected-work'), Path('private-temp'))
        self.assertIn('ERROR_INVALID_OWNER', message)
        self.assertIn('workspace or', message.lower())

    def test_other_failure_keeps_stage_and_code_without_invented_owner_cause(self):
        message = sandbox._native_failure_message(
            {'stage': 'workspace_acl', 'win32Error': 5}, Path('selected-work'), Path('private-temp'))
        self.assertIn('workspace_acl', message)
        self.assertIn('Win32 5', message)
        self.assertNotIn('ERROR_INVALID_OWNER', message)

    def test_new_owner_policy_rejection_mentions_token_default_owner(self):
        message = sandbox._native_failure_message(
            {'stage':'validate_workspace','win32Error':1307,'ownerPolicy':'user-or-token-default-owner'},
            Path('selected-work'),Path('private-temp'))
        self.assertIn('token default owner',message)


if __name__ == '__main__':
    unittest.main()
