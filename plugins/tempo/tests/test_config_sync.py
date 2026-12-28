"""The tracker sync's already-in-the-status cases (#220). Kept apart from test_config.py, whose
reproduction test the bug flow guards by the file's blob; it reuses that file's fixtures."""
import os
import unittest
from pathlib import Path

import test_config as tc


@unittest.skipIf(tc.SKIP, tc.SKIP)
class ConfigSync(unittest.TestCase):
    setUp = tc.Config.setUp
    write = tc.Config.write
    cfg = tc.Config.cfg

    def fake_atl(self, get_body, move_body="print('moved')"):
        d = self.tmp / "claude" / "plugins" / "cache" / "m" / "atlassian-multi" / "0.2.0" / "skills" / "atlassian-multi" / "scripts"
        d.mkdir(parents=True, exist_ok=True)
        (d / "atl.py").write_text("import json, sys\ncmd, key = sys.argv[2], sys.argv[3]\n"
                                  f"if cmd == 'get':\n{get_body}\n"
                                  f"if cmd == 'move':\n    {move_body}\n    sys.exit(0)\n"
                                  "sys.exit(f'atl: unexpected {sys.argv[1:]}')\n")

    def test_sync_falls_back_to_the_move_when_the_status_cannot_be_read(self):  # #220
        self.write(tc.OLD.split("task:")[0] + tc.TRACKERS.replace("sync: {assign: true, start: In Progress}",
                                                            "sync: {start: In Progress, pr: In Review}"))
        for get in ("    sys.exit('atl: boom')", "    print(json.dumps({'key': key, 'fields': {}}))\n    sys.exit(0)",
                    "    print('not json')\n    sys.exit(0)"):
            self.fake_atl(get)
            self.assertEqual(self.cfg("sync", "pr", "--text", "POD-3"), "MOVED: POD-3 -> In Review\n", get)
        self.fake_atl("    sys.exit('atl: boom')", "sys.exit('atl: no transition')")
        self.assertEqual(self.cfg("sync", "pr", "--text", "POD-3"),
                         "WARN: moving POD-3 to In Review failed: atl: no transition\n")

    def test_sync_of_a_github_item_already_in_the_status_is_ok_and_not_moved(self):  # #220
        self.write(tc.OLD.split("task:")[0] + tc.TRACKERS.replace("sync: {pr: In review}", "sync: {pr: In review, project: o/1}"))
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        log = self.tmp / "gh.log"
        gh = bin_ / "gh"
        gh.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            f"open({str(log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
            "a = sys.argv[1:3]\n"
            "if a == ['issue', 'view']: print('https://github.com/o/r/issues/215')\n"
            "elif a == ['project', 'view']: print(json.dumps({'id': 'P1'}))\n"
            "elif a == ['project', 'item-list']: print(json.dumps({'items': ["
            "{'id': 'I0', 'status': 'Todo', 'content': {'url': 'https://github.com/o/r/issues/1'}},"
            "{'id': 'I1', 'status': 'In Review', 'content': {'url': 'https://github.com/o/r/issues/215'}}]}))\n"
            "elif a == ['project', 'field-list']: print(json.dumps({'fields': [{'name': 'Status', 'id': 'F', "
            "'options': [{'name': 'In Review', 'id': 'O1'}]}]}))\n"
            "elif a == ['project', 'item-add']: print(json.dumps({'id': 'I1'}))\n"
            "else: sys.exit('gh: unexpected ' + ' '.join(sys.argv[1:]))\n")
        gh.chmod(0o755)
        self.env = {**self.env, "PATH": f"{bin_}{os.pathsep}{self.env['PATH']}"}
        self.assertEqual(self.cfg("sync", "pr", "--text", "#215"), "SYNC: OK (already in In review)\n")
        self.assertNotIn("item-edit", log.read_text())

    def test_forward_moves_only_from_a_status_tempo_gave(self):  # #354
        self.write(tc.OLD.split("task:")[0] + tc.TRACKERS.replace(
            "sync: {assign: true, start: In Progress}", "sync: {start: In Progress, pr: In Review, merged: In QA}"))
        for get, said in (("In Review", "MOVED: POD-3 -> In QA"), ("In QA", "SYNC: OK (already in In QA)"),
                          ("Released", "SYNC: LEFT (POD-3 is in Released, not where TEMPO put it)")):
            self.fake_atl(f"    print(json.dumps({{'fields': {{'status': {{'name': '{get}'}}}}}}))\n    sys.exit(0)")
            self.assertEqual(self.cfg("sync", "merged", "--forward", "--text", "POD-3"), said + "\n")
        self.fake_atl("    sys.exit('atl: boom')")
        self.assertIn("WARN: POD-3 not moved", self.cfg("sync", "merged", "--forward", "--text", "POD-3"))


if __name__ == "__main__":
    unittest.main()
