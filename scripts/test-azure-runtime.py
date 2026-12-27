"""Offline publication tests using simulated Git and registry responses."""
import unittest
from unittest.mock import patch

import publish_runtime as publisher


class PublicationTests(unittest.TestCase):
    def test_numeric_patch_and_retry(self):
        tags = [("v0.1.9", "a"), ("v0.1.10", "b"), ("v0.2.14", "c"), ("v0.1.11-rc", "d")]
        self.assertEqual(publisher.choose_tag("0.1.0", "e", tags), ("v0.1.11", False))
        self.assertEqual(publisher.choose_tag("0.1.0", "b", tags), ("v0.1.10", True))
        self.assertEqual(publisher.choose_tag("0.3.0", "a", tags), ("v0.3.0", False))

    def publish(self):
        return publisher.publish("local", ["ghcr", "acr"], "0.1.0", "main", "org/service")

    @patch.object(publisher, "exists", return_value=False)
    @patch.object(publisher, "copy")
    @patch.object(publisher, "command", side_effect=["v0.1.2\told", "", "main"])
    def test_version_and_aliases_need_no_digest(self, command, copy, exists):
        self.assertEqual(self.publish(), "v0.1.3")
        self.assertIn("ref=refs/tags/v0.1.3", command.call_args_list[1].args)
        self.assertEqual([call.args[1] for call in copy.call_args_list],
                         ["ghcr:v0.1.3", "acr:v0.1.3", "ghcr:latest", "acr:latest"])

    @patch.object(publisher, "exists", side_effect=[True, False])
    @patch.object(publisher, "copy")
    @patch.object(publisher, "command", side_effect=["v0.1.2\tmain", "newer"])
    def test_retry_repairs_only_missing_copy(self, command, copy, exists):
        with patch.object(publisher, "image_revision", return_value="main"):
            self.publish()
        copy.assert_called_once_with("docker://ghcr:v0.1.2", "acr:v0.1.2")

    @patch.object(publisher, "exists", side_effect=[True, False])
    @patch.object(publisher, "copy")
    @patch.object(publisher, "command", side_effect=["v0.1.2\tmain", "newer"])
    def test_unrelated_retry_source_is_not_copied(self, command, copy, exists):
        with patch.object(publisher, "image_revision", return_value="other"):
            self.publish()
        copy.assert_called_once_with("docker-archive:local", "acr:v0.1.2")

    @patch.object(publisher, "exists", return_value=True)
    @patch.object(publisher, "copy")
    @patch.object(publisher, "command", side_effect=["v0.1.2\tmain", "main"])
    def test_retry_never_promotes_an_unrelated_registry_copy(self, command, copy, exists):
        with patch.object(publisher, "image_revision", return_value="other"):
            self.publish()
        self.assertEqual([item.args for item in copy.call_args_list], [
            ("docker-archive:local", "ghcr:latest"),
            ("docker-archive:local", "acr:latest"),
        ])

    @patch.object(publisher, "exists", return_value=False)
    @patch.object(publisher, "copy", side_effect=RuntimeError("write failed"))
    @patch.object(publisher, "command", side_effect=["", ""])
    def test_push_failure_propagates(self, command, copy, exists):
        with self.assertRaisesRegex(RuntimeError, "write failed"):
            self.publish()


if __name__ == "__main__":
    unittest.main()
