# architect, mode SPEC+HANDOFF
Part of the TEMPO architect agent. The shared rules are in the agent's own instructions.

## Mode SPEC+HANDOFF (feature, M and L)
1. Run Mode SPEC, then Mode HANDOFF on the Spec you wrote, in the same run. `spec.md` is the plan Jorge approves; the orders are parts of it and decide nothing it does not say.
2. Write the orders for the recommended option of each open decision. IF a D-n has `Recommended: NIL`, THEN stop after the Spec and reply as SPEC does.
3. M lane: `wo-01.md`, at most `wo-02.md`. L lane: as many as the scopes need, or `SPLIT` (HANDOFF 1.3).
4. Run `tempo_spec_slice.py <task folder>` and `tempo_cost.py <task folder>` last, and fix what they name. Reply with the SPEC and the HANDOFF reply lines.
