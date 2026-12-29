"""The campaign status ETA (GitHub issue #214): it names its day when far ahead, moves as nodes finish, and is
`-` when a pending node has no estimate. Run from plugins/tempo/tests, like the other files."""
import unittest

from test_campaign import Base, node, edge, tc


class Eta(Base):
    def issue_214_plan(self):
        est = {"A": 18, "B": 24, "C": 6, "D": 14, "E": 10, "F": 6}
        self.campaign(self.plan([node(i, estimate_hours=h) for i, h in est.items()],
                                [edge("A", "B"), edge("B", "C"), edge("D", "E"), edge("E", "F")]))
        start = self.clock
        r = self.rec()
        r["started"] = start
        for i in ("A", "D"):
            r["nodes"][i].update(status="RUNNING", started_at=start)
        tc._save(r)
        return start

    def test_status_eta_moves_by_the_remaining_estimate_when_a_critical_node_finishes(self):
        start = self.issue_214_plan()
        self.at(start + 85 * 60)
        before = tc.status_body("camp-1")["campaigns"][0]["eta"]
        r = self.rec()
        r["nodes"]["A"].update(status="DONE", ended_at=self.clock)
        tc._save(r)
        c = tc.status_body("camp-1")["campaigns"][0]
        self.assertLess(c["eta"], before)
        self.assertAlmostEqual(c["eta"], self.clock + 30 * 3600, delta=60)  # B 24 h + C 6 h
        self.assertGreaterEqual(c["eta"], self.clock)
        line = self.run_main("status", "camp-1").splitlines()[0]
        self.assertAlmostEqual(c["eta_low"], self.clock + 18 * 3600, delta=60)  # each a guess: 0.6 to 1.6 of its estimate
        self.assertAlmostEqual(c["eta_high"], self.clock + 48 * 3600, delta=60)
        self.assertIn(f"ETA {tc.when(c['eta_low'])}-{tc.when(c['eta_high'])}", line)

    def test_status_eta_is_a_dash_when_a_pending_node_has_no_estimate(self):
        self.issue_214_plan()
        r = self.rec()
        del r["est"]["B"]
        tc._save(r)
        c = tc.status_body("camp-1")["campaigns"][0]
        self.assertIsNone(c["eta"])
        self.assertIsNone(c["eta_hours"])
        line = self.run_main("status", "camp-1").splitlines()[0]
        self.assertRegex(line, r"  ETA -(?:  |$)")


if __name__ == "__main__":
    unittest.main()
