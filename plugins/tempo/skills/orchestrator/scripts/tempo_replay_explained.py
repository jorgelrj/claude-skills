"""The mismatches of the replay (tempo_replay.py) where the engine is right and the log is not: docs/tempo-engine-design.md, section 6.

EXPLAINED: {(stage, step code, event name): (class, rule number, reason)}. A row covers every mismatch of its shape, so
one is added only after each mismatch of that shape was read in its log beside the rule. A shape that holds one fault of
a stage rule gets no row. Classes: OLD-FLOW, the log follows the flow before the engine; DEPARTED, the run left the
rules; MISSING-INPUT, the log does not hold what the engine reads.
"""

# No git state is in a log, so beside a running agent the BUILD and INTEGRATE rules can only say `WAIT agents`.
_NO_GIT = ("MISSING-INPUT", "3.8.4", "a log holds no git state, so no step beside a running agent can be asked: the "
           "starts were a builder, an order check, an amendment, a review or QA round, or a role of the older flow")
_NEXT = ("OLD-FLOW", "2.5", "the older flow kept its Next action beside running agents; a moved stage reads none")

EXPLAINED = {
    **{(stage, "agents", "agent"): _NO_GIT for stage in ("BUILD", "INTEGRATE")},
    **{(stage, "agents", "overlap"): ("MISSING-INPUT", "3.9.1.2", "the merge that records it needs git, which no log "
                                      "holds; the older flow merged while its stage was still BUILD")
       for stage in ("BUILD", "INTEGRATE")},
    **{(stage, "agents", "bump"): ("MISSING-INPUT", "3.9.1.3", "a review round started beside agents: whether it is "
                                   "owed there is read from git, which no log holds") for stage in ("BUILD", "INTEGRATE")},
    **{(stage, "agents", "set"): _NEXT for stage in ("BUILD", "INTEGRATE")},
    **{(stage, "agents", "decide"): ("OLD-FLOW", "2.5", "a choice at a stop was recorded while agents ran; it is no "
                                     "step of the stage") for stage in ("BUILD", "INTEGRATE", "HANDOFF")},
    **{(stage, "agents", "wait"): ("OLD-FLOW", "2.5", "a question was raised while an agent ran; it is no step of the "
                                   "stage") for stage in ("BUILD", "INTEGRATE")},
    ("TRIAGE", "triage", "decide"): ("OLD-FLOW", "1.4", "a small ask of the start is recorded while the stage is "
                                     "TRIAGE"),
    ("TRIAGE", "triage", "log"): ("MISSING-INPUT", "3.1 Call", "the Task Card was written with no agent event, so the "
                                  "log does not show it before the step"),
    ("TRIAGE", "agents", "agent"): ("OLD-FLOW", "2.7", "a scout was started before the log that closes triage"),
    ("TRIAGE", "agents", "set"): ("OLD-FLOW", "3.1 Route", "the lane and Critical were set before the log that closes "
                                  "triage; one run was stopped by the person"),
    ("TRIAGE", "triage", "set"): ("OLD-FLOW", "3.1 Route", "these runs set the lane before the log that closed triage; "
                                  "in one the step only recorded the next action before calling triage"),
    ("TRIAGE", "ticket-sync", "set"): ("DEPARTED", "3.1 Ticket sync", "the lane was set before the start sync ran"),
    ("EXPLORE", "search", "agent"): ("MISSING-INPUT", "3.2 Search", "the search writes context.md with no event; in "
                                     "one log triage ran again after an answer, which no log holds"),
    ("EXPLORE", "search", "log"): ("MISSING-INPUT", "3.2 Search", "the search writes context.md with no event"),
    ("EXPLORE", "search", "set"): ("MISSING-INPUT", "3.2 Search", "the search writes context.md with no event"),
    ("EXPLORE", "search", "wait"): ("MISSING-INPUT", "2.4", "a question was raised about a source, which no log holds"),
    ("EXPLORE", "agents", "agent"): ("DEPARTED", "3.2 L lane", "more scouts were started than the two of a lane"),
    ("EXPLORE", "agents", "set"): ("OLD-FLOW", "3.6 Pattern task", "the pattern flag was set while the scouts ran"),
    ("REPRODUCE", "reproducer", "set"): ("OLD-FLOW", "3.1 Route", "the lane was set after the log that closed triage; "
                                         "one run was stopped by the person"),
    ("REPRODUCE", "reproducer", "decide"): ("OLD-FLOW", "1.4", "a small ask of the start is recorded late"),
    ("SPEC", "precheck", "log"): ("OLD-FLOW", "3.6 Log", "the older flow logged spec.md before the pre-check; the "
                                  "engine logs it once, after its checks"),
    ("SPEC", "architect", "log"): ("MISSING-INPUT", "3.6 One plan", "the Spec was written with no agent event"),
    ("SPEC", "agents", "agent"): ("OLD-FLOW", "3.6 Pre-check", "the older log did not close the pre-check or the "
                                  "architect before the next start, or ran the two together"),
    ("SPEC", "agents", "set"): ("OLD-FLOW", "2.5", "the older flow moved the stage and kept its Next action beside "
                                "running agents"),
    ("SPEC", "agents", "decide"): ("OLD-FLOW", "3.6 Gate", "the gate was answered while the log still listed the "
                                   "pre-check"),
    ("HANDOFF", "agents", "agent"): ("OLD-FLOW", "3.7 Call", "a plan changed after a review went through HANDOFF with "
                                     "an agent of the older flow still listed"),
    ("HANDOFF", "agents", "set"): ("DEPARTED", "10.4", "the person stopped the run while the architect ran"),
    ("HANDOFF", "architect", "set"): ("MISSING-INPUT", "3.7 Call", "the orders of a slice were written by its parent's "
                                      "plan, which its own log does not hold"),
}
