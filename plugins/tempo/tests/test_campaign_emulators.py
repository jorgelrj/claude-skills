"""A heavy campaign node counts against max_emulators only at a stage that can use a device, or before its stage is
known (GitHub issue #242). Run from plugins/tempo/tests, like the other files."""
import unittest

from test_campaign import Base, node, tc


class HeavyStageEmulators(Base):
    def heavy_pair_at(self, stage, emulators, max_emulators=1):
        self.set_machine(emulators=0)
        self.campaign(self.plan([node("H1", heavy=True, lane="S"), node("H2", heavy=True, lane="S")]),
                      max_emulators=max_emulators)
        self.tick()
        self.assertEqual(self.started(), ["H1"])
        self.fleet_set("H1", status="RUNNING", task_state={"status": "RUNNING", "stage": stage})
        self.set_machine(emulators=emulators)
        self.at(self.clock + 121)
        self.tick()

    def assert_h2_waits(self):
        self.assertEqual(self.started(), ["H1"])
        self.assertEqual(self.rec()["hold"], "emulators: 1 in use (max 1)")
        self.assertEqual(self.rec()["nodes"]["H2"]["reason"], "waits: 1 emulators in use (max 1)")

    def test_a_heavy_node_at_build_still_counts_with_no_emulator_up(self):
        self.heavy_pair_at("BUILD", 0)
        self.assert_h2_waits()

    def test_a_heavy_node_at_integrate_still_counts_with_no_emulator_up(self):
        self.heavy_pair_at("INTEGRATE", 0)
        self.assert_h2_waits()

    def test_a_heavy_node_at_qa_still_counts_with_no_emulator_up(self):
        self.heavy_pair_at("QA", 0)
        self.assert_h2_waits()

    def test_a_heavy_node_at_joint_qa_still_counts_with_no_emulator_up(self):
        self.heavy_pair_at("JOINT-QA", 0)
        self.assert_h2_waits()

    def test_a_heavy_node_at_ci_wait_still_counts_while_an_emulator_runs(self):
        self.heavy_pair_at("CI-WAIT", 1)
        self.assert_h2_waits()


if __name__ == "__main__":
    unittest.main()
