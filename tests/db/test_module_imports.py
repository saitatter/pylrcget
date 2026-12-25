import subprocess
import sys
import unittest


class DatabaseModuleImportTests(unittest.TestCase):
    def test_database_modules_import_on_their_own(self):
        for module in ("db.database", "db.migrations"):
            result = subprocess.run([sys.executable, "-c", f"import {module}"], check=False, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
