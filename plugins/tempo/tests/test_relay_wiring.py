"""The instructions that send a worker's question through the notifier: the fleet and campaign sessions run `relay`
before they ask Jorge, and a worker sends no push of its own.

Run: python3 -m unittest discover -s <plugin>/tests -v
"""
import re
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
DEFINITION = "`<notify>` is `python3 <orch>/scripts/tempo_notify.py`"
FALLBACK = "with `python` in place of `python3` when `python3` is missing or is only the Microsoft Store alias"


def read(*parts):
    return PLUGIN.joinpath(*parts).read_text(encoding="utf-8")


def step(text, number):
    """Step `number` of a command file, up to the next step."""
    found = re.search(rf"^{number}\. .*?(?=^\d+\. |\Z)", text, re.M | re.S)
    return found.group(0) if found else ""


class Wiring(unittest.TestCase):
    def test_the_session_commands_relay_through_the_notifier(self):
        for command, number in (("fleet.md", 9), ("campaign.md", 10)):
            with self.subTest(command=command):
                text = read("commands", command)
                definition = next((x for x in step(text, 1).splitlines() if DEFINITION in x), "")
                self.assertIn(FALLBACK, definition)
                watch = step(text, number)
                rule = next((x for x in watch.splitlines() if "Only these are mine" in x), "")
                self.assertIn('Before you relay a worker\'s question to me, run `<notify> relay "<file>"`', rule)
                self.assertIn("GATE-PR draft", rule)
                self.assertIn("needs no relay", rule)
        with self.subTest(where="orchestrator 3.2"):
            line = next(x for x in read("skills", "orchestrator", "SKILL.md").splitlines() if x.startswith("3.2 "))
            self.assertIn("A task with `fleet:` in `state.json` sends no model-side push notification", line)


if __name__ == "__main__":
    unittest.main()
