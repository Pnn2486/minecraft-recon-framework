"""Checks that every GitHub Action used by the workflows is pinned to an exact commit"""

import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)", re.MULTILINE)
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")


@unittest.skipUnless(WORKFLOWS.is_dir(), "the workflow files are not part of this copy")
class TestWorkflows(unittest.TestCase):
    def test_actions_are_pinned_to_a_commit(self) -> None:
        # A tag such as v4 can be moved by the action's owner, a commit cannot
        for path in sorted(WORKFLOWS.glob("*.yml")):
            for reference in USES.findall(path.read_text(encoding="utf-8")):
                with self.subTest(file=path.name, action=reference):
                    self.assertRegex(reference, PINNED)

    def test_checkout_does_not_keep_the_token(self) -> None:
        for path in sorted(WORKFLOWS.glob("*.yml")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                self.assertEqual(text.count("actions/checkout@"), text.count("persist-credentials: false"))


if __name__ == "__main__":
    unittest.main()
