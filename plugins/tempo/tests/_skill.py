"""The orchestrator's rules as one text: its rare cases are in references/, and a rule is the same rule in either place."""
import re
from pathlib import Path

ORCH = Path(__file__).resolve().parents[1] / "skills" / "orchestrator"


def orchestrator():
    """references/*.md, then SKILL.md: a search for a rule's number finds its full text before the line that points at it.

    references/start.md comes last of the references: it holds pointers of its own (1.10.2.2), which follow the full rule.
    """
    files = sorted((ORCH / "references").glob("*.md"), key=lambda p: (p.name == "start.md", p.name))
    files.append(ORCH / "SKILL.md")
    return "\n".join(p.read_text(encoding="utf-8") for p in files)


def numbers():
    """Every number a rule can be cited by: `3.12.1` (a heading), `3.12.1.2.7` (step 2.7 under it), `1.0.7.2` (a line's own number)."""
    out = set()
    for p in [ORCH / "SKILL.md", *(ORCH / "references").glob("*.md")]:
        head, chain = "", []  # chain: (indentation, number) of the lines above
        for line in p.read_text(encoding="utf-8").splitlines():
            m = re.match(r"#{2,4} (\d+(?:\.\d+)*),? ", line)
            if m:
                head, chain = m[1], []
                out.add(head)
                step = re.search(r", step (\d+)", line)
                if step:
                    chain = [(-1, step[1])]
                continue
            m = re.match(r"( *)(?:- )?(\d+(?:\.\d+)*)[. ]", line)
            if not m:
                continue
            chain = [c for c in chain if c[0] < len(m[1])]
            n = m[2]
            out |= {n, f"{head}.{n}", f"{head}.{'.'.join([*(c[1] for c in chain), n])}"}
            if chain:
                out.add(f"{head}.{chain[-1][1]}.{n}")
            chain.append((len(m[1]), n))
    return out
