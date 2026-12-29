"""The one reader of ``` fences in TEMPO's documents: which lines are quoted text. It imports nothing of TEMPO."""
import re

MARK = re.compile(r"\s*(`{3,})[^`]*$")  # opens or closes a fence; ```cmd``` on one line does neither


def fences(lines):
    """(for each line, whether it stands in a fence, its marks too; whether every fence is closed). A fence ends at a mark
    of at least as many backticks as the one that opened it, so ```` quotes text that holds ``` itself."""
    out, width = [], 0
    for line in lines:
        m = MARK.match(line)
        out.append(bool(width or m))
        if m and not width:
            width = len(m[1])
        elif m and len(m[1]) >= width:
            width = 0
    return out, not width


def quoted(lines):
    """fences() for a reader that must lose nothing: a document that leaves a fence open quotes no line."""
    out, closed = fences(lines)
    return out if closed else [False] * len(out)
