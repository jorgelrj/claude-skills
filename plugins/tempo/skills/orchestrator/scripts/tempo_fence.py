"""The one reader of ``` fences in TEMPO's documents: which lines are quoted text, and the body of a section. It imports nothing of TEMPO."""
import re

MARK = re.compile(r"\s*(`{3,})[^`]*$")  # opens or closes a fence; ```cmd``` on one line does neither
# A fence may also open on a bullet, or after its label: `- Evidence: ```py`.
OPENS = re.compile(r"\s*(?:(?:[-*+]|\d+\.)\s+)?(?:[^`]*:\s*)?(`{3,})[^`]*$")


def fences(lines):
    """(for each line, whether it stands in a fence, its marks too; the number of the line whose fence is left open, or
    None). A fence ends at a mark of at least as many backticks as the one that opened it, so ```` quotes text that holds
    ``` itself. A line with words before its opening mark is not quoted."""
    out, width, start = [], 0, None
    for n, line in enumerate(lines, 1):
        m = (MARK if width else OPENS).match(line)
        out.append(bool(width) or MARK.match(line) is not None)
        if m and not width:
            width, start = len(m[1]), n
        elif m and len(m[1]) >= width:
            width, start = 0, None
    return out, start


def quoted(lines):
    """fences() for a reader that must lose nothing: a document that leaves a fence open quotes no line."""
    out, start = fences(lines)
    return out if start is None else [False] * len(out)


def section(text, n):
    """The body of the `## <n> ...` section of a document, or ''. A heading inside a fence is quoted text."""
    out, lines = None, text.split("\n")
    for line, hidden in zip(lines, quoted(lines)):
        if not hidden and re.match(r"##\s", line):
            if out is not None:
                break
            if re.match(rf"##\s+{n}(?:[.):]|\s|$)", line):
                out = [""]
                continue
        if out is not None:
            out.append(line)
    return "" if out is None else "\n".join(out) + "\n"
