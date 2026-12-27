"""Check package versions without changing the repository manifest."""

import runpy
import tempfile
import unittest
from pathlib import Path

check = runpy.run_path(str(Path(__file__).with_name("check-version-policy.py")))["check"]


class VersionPolicyTests(unittest.TestCase):
    def test_numeric_versions_across_release_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for version in ("0.24.0", "1.0.0", "12.34.56"):
                with self.subTest(version=version):
                    (root / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n')
                    check(root)

    def test_incomplete_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pyproject.toml").write_text('[project]\nversion = "1.2"\n')
            with self.assertRaises(ValueError):
                check(root)


if __name__ == "__main__":
    unittest.main()
