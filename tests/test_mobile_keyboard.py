"""Synthetic frontend checks; no real account data or remote browser needed."""
import shutil
import subprocess
import unittest
from pathlib import Path


class MobileKeyboardTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is needed for frontend checks')
    def test_mobile_typing_focus_keys_and_private_input_lifecycle(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(['node', 'tests/mobile_keyboard.cjs'], cwd=root, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
