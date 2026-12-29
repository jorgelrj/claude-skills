#!/usr/bin/env python3
"""TEMPO asks: the record behind the waiting list (`tempo_dash.py waiting`). Standard library only.

Everything that waits on a person, or on the session that runs a campaign or a fleet, is one row of the store's `asks`,
named A-n: a task's wait (written by `tempo_state.py wait` itself), a need of a campaign or a fleet worker, the green PR of
a finished task, a session that ended in the middle of a task, a question a session asked itself (`add`), and a permission
prompt nobody answered for two minutes (hooks/ask_prompt.py; answered only in its session). A row is
closed when its wait is settled. A new source of asks needs no change here: any open row of a source this script does not
derive is on the list as its `item` says.

Usage: tempo_asks.py <command> [args]
  add    --kind KIND (--file F | --text T) [--recommend R] [--campaign ID] [--node N] [--pr URL] [--blocks B] [--repo DIR]
                         record a question this session asks a person: it is on the list, sends one alert and its reminders,
                         until `close`. With --pr it closes by itself once that PR merged or closed. The same words again
                         (for the same campaign or repo, node, kind and PR) are the same row; other words are a question of
                         their own, so close the one they replace. KIND is a free word: scope, replan, skip, merge,
                         cleanup, question. Prints `ASK: A-n <question>` and how to close it.
  close  A-n [--answer W] [--why W]
                         the question is answered or no longer needed. For a PR to merge, or a session that ended:
                         leave it off the list from now on. Any other ask is refused: it ends when its wait does.
  critical [FILE]        the critical list, the only questions a person still answers once a campaign or batch was approved.
                         With FILE (an esc-N.md, spec.md or plan.md): `CRITICAL: <code> <why>`, exit 3, or `CRITICAL: NO`,
                         exit 0: the session that runs the campaign or batch takes its recommendation.
  check  [--repo DIR]    ask GitHub now about every PR that TEMPO records as open for this repo: one `OPEN: <url> ...` line for
                         each that is, `UNVERIFIED: <url> ...` for one GitHub did not answer for, then `CHECK: ...`
  sync   [--alert]       bring the rows in line with what waits now, and with --alert send what is due (tempo_notify.py). The
                         supervisors and the scheduled job run it.
Exit 0 ok, 1 refused, 4 old files not imported, 5 the store cannot be used.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_os  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_state  # noqa: E402

DERIVED = ("task", "campaign", "fleet", "pr", "gone")  # the sources tempo_dash.waiting_body finds anew at each look
SESSION_HOLD_MIN = 10  # minutes a session that watches its workers has to answer what is its own to answer
AWAY_S = 1800  # a person who wrote nothing for this long comes back: the whole list is shown

FREES_AFTER_S = 600  # a task that waited longer than this for an answer no longer takes a place or weight (tempo_procs, fleet, campaign)

# THE CRITICAL LIST. After the yes that starts a campaign or a batch, only these need a person; every other question takes
# its recommendation. This is the one place that says so: the skill and the commands point here (`critical`).
CRITICAL = {
    "DATA": "real data lost or migrated",
    "SECRETS": "secrets, accounts or money",
    "ACCESS": "permissions opened",
    "HIGH": "a HIGH finding shipped",
    "SCOPE": "scope added, or a ticket line dropped (a deploy, a force-push or a deleted remote branch is added scope)",
    "SOURCE": "a missing source: only a person has it",
    "NO-RECOMMENDATION": "a question with no recommendation, or a second CI-STUCK, CHILD-STOPPED, AUDIT, REPRO-TEST, or LOOP-LIMIT of QA or an integrate: "
                         "the first recommendation did not settle it (a FIX-CHAIN or a LOOP-LIMIT of reviews is not one, however often it comes)",
}
KIND_CRITICAL = {"GATE-PR": "HIGH", "MISSING-SOURCE": "SOURCE", "NO-REPRO": "SOURCE"}  # whatever the file says
RETRIES = {"CI-STUCK", "CHILD-STOPPED", "AUDIT", "REPRO-TEST"}  # and a LOOP-LIMIT from QA or an integrate: a second one says that trying again did not help
GATES = {"spec.md": 1, "plan.md": 7, "GATE-SPEC": ("spec.md", 1), "GATE-PLAN": ("plan.md", 7)}  # the section of its decisions
KIND_WORD = re.compile(r"\b[A-Z][A-Z-]+[A-Z]\b")
MARK = re.compile(r"^[-\s]*Critical\s*:[ \t]*([A-Z-]*)[ \t]*(\|)?", re.M | re.I)
D_MARK = re.compile(r"\bCritical\s*:[ \t]*([A-Z-]*)[ \t]*(\|)?[^\n]*?(?=\bCOSTLY:|\n|\Z)", re.I)  # of one D-n, in its own line
SURE = re.compile(r"\b(DATA|ACCESS) risk\b|NEEDS-JORGE|\b(?:cannot|can't|can not) be undone\b|\birreversibl[ey]\b")
_LOSE = (r"(?<![-\w])(?:delet\w+|drop(?:s|ped|ping)?|eras\w+|reset\w*|wip(?:e|es|ed|ing)|purg\w+|truncat\w+|overwrit\w+|destroy\w*|los(?:e|es|t|ing|s)|"
         r"remov(?:e|es|ed|ing)|migrat\w+|backfill\w*)\b")
_DATA = r"\b(?:data|rows?|records?|tables?|columns?|databases?|production|histor(?:y|ies)|backups?|user files?|uploads?)\b"
WORDS = (  # broad: what a request may lead to, asked about before the start (risks_of)
    ("DATA", re.compile(rf"{_LOSE}[^.;\n]{{0,60}}{_DATA}|{_DATA}[^.;\n]{{0,60}}{_LOSE}|"
                        r"\b(?:delet|eras|wip|purg|truncat|destroy)\w*\s+(?:all|every|each)\b", re.I)),
    ("SECRETS", re.compile(r"\b(?:secrets?|passwords?|credentials?|(?:api|private)[- ]keys?|money|billing|refunds?|purchas\w+|paid (?:plan|tier|service)s?|"
                           r"test accounts?|LIVE-ACCESS)\b", re.I)),
    ("ACCESS", re.compile(r"\b(?:open|grant|widen|loosen|relax|lift|remov|skip|drop)\w*\b[^.;\n]{0,40}\b(?:permissions?|access|roles?|auth|authentication|authorization|sign-?in|login)\b|"
                          r"\bwithout (?:an? )?(?:permission|role|auth|authentication|authorization|sign(?:ing)?[- ]?in|log(?:ging)?[- ]?in)\b|"
                          r"\b(?:public|anonymous|everyone|anyone|any user)\b[^.;\n]{0,40}\b(?:access|read|writ|edit|export|delet)\w*", re.I)),
)
# What a choice does when it is taken, though its writer marked it NO. An act and its object, never a noun alone: a label, a
# column of a screen or an index is no loss. The mark is what decides; this catches one that is plainly wrong.
_UI = (r"(?:buttons?|links?|icons?|labels?|names?|titles?|headers?|footers?|toolbars?|menus?|dialogs?|modals?|toasts?|tabs?|pages?|screens?|views?|"
       r"forms?|fields?|inputs?|chips?|badges?|filters?|columns?|cells?|widths?|heights?|layouts?|positions?|logs?|levels?|errors?|messages?|"
       r"endpoints?|routes?|handlers?|helpers?|flags?|caches?|fixtures?|components?|hooks?|dates?|status|scripts?|workflows?|previews?|steps?)")
_LOSES = _LOSE.replace(r"migrat\w+", "migrat(?:e|es|ed|ing)")  # not a migration, which may only add
NO_ACT = re.compile(
    rf"\b(?:tables?|rows?|columns?|records?|data|histor(?:y|ies)|uploads?|passwords?|credentials?|secrets?|tokens?|billing|refunds?|access|roles?|"
    rf"permissions?|log-?in|sign-?in|auth\w*|scope|delet(?:e|ion)|deploy(?:ment)?)(?:'s)?\s+{_UI}\b|"
    r"\bdeleted\s+(?:rows?|records?)\b|\b(?:unsaved|form|test|seed|mock|fixture|sample|cached)\s+(?:\w+\s+)?(?:data|rows?|records?)\b|"
    r"\b(?:rows?|records?|data)\s+(?:from|in|of)\s+(?:the\s+)?(?:\w+\s+)?(?:fixtures?|cache|seed|mocks?|view|filter)\b|"
    r"\b(?:no|not|never|without(?: an?)?)\s+(?:be\s+)?(?:re)?deploy\w*|\bdrag[- ]and[- ]drop\b|\b(?:each|the|a|on) drop\b", re.I)
_RECORDS = (r"\b(?:customers?|users?|accounts?|orders?|invoices?|payments?|subscriptions?|members?|tenants?|profiles?|bookings?|messages?|"
            r"documents?|attachments?|entries|files? of (?:users|customers))\b")
CHOICE = (
    ("DATA", re.compile(
        rf"{_LOSES}[^.;\n]{{0,60}}{_DATA}|{_DATA}[^.;\n]{{0,60}}{_LOSES}|"
        rf"\b(?:hard[- ])?(?:delet|eras|wip|purg|truncat|destroy)\w*[^.;\n]{{0,40}}{_RECORDS}|"
        rf"\bremov(?:e|es|ed|ing)\b[^.;\n]{{0,30}}\b(?:customers|users|accounts|orders|invoices|payments|subscriptions|members|tenants|profiles|bookings)\b(?!\s+{_UI})|"
        r"\b(?:delet|eras|wip|purg|truncat|destroy)\w*\s+(?:all|every|each)\b|\bdata migration\b|\bmerg\w+\s+(?:the\s+)?duplicate|"
        r"\b(?:convert|rewrit|updat|chang|clos|overwrit|migrat|set)\w*[^.;\n]{0,20}\b(?:stored|existing)\s+(?:\w+\s+)?(?:values?|data|rows?|records?|"
        r"customers?|users?|accounts?|orders?|invoices?|payments?|entries)\b|"
        r"\b(?:run|execut|writ|appl)\w*\b[^.;\n]{0,40}\b(?:live|production|prod)\s+(?:db|databases?|data)\b", re.I)),
    ("SECRETS", re.compile(
        r"\b(?:us|shar|creat|rotat|revok|stor|cop|send|ask|get|need|past|read|expos|print|commit|issu)(?:e|es|ed|ing|s|y|ies|ied|t)?\b[^.;\n]{0,40}"
        r"\b(?:secrets?|passwords?|credentials?|(?:api|private|access)[- ]keys?|test accounts?)\b|"
        r"\b(?:production|prod|live|real)\s+(?:\w+\s+){0,2}(?:tokens?|keys?|accounts?)\b|\b(?:pay|buy|spend)(?:s|ing)?\b|\bpurchas\w+|\brefund\w*|"
        r"\bpaid (?:plan|tier|service)s?\b|\bupgrad\w*[^.;\n]{0,30}\b(?:plan|subscription|tier)\b|\$ ?\d|\b\d+ ?(?:USD|EUR)\b|\bLIVE-ACCESS\b", re.I)),
    ("ACCESS", re.compile(
        r"\b(?:open|grant|widen|loosen|relax|lift|remov|skip|drop|disabl|bypass)\w*\b[^.;\n]{0,40}\b(?:permissions?|access|roles?|auth|authentication|"
        r"authorization|sign-?in|log-?in|RLS|row[- ]level security)\b|"
        r"\bwithout (?:an? )?(?:permission|role|auth|authentication|authorization|sign(?:ing)?[- ]?in|log(?:ging)?[- ]?in)\b|"
        r"\b(?:public|anonymous|everyone|anyone|any user)\b[^.;\n]{0,40}\b(?:access|read|writ|edit|export|delet|see|view)\w*|"
        r"\bgiv(?:e|es|ing)\b[^.;\n]{0,40}\b(?:access|permissions?|roles?)\b|\bmak(?:e|es|ing)\b[^.;\n]{0,40}\bpublic\b(?!\s+\w)|"
        r"\ballow\w*\s+(?:every|all|any)\s+(?:origin|user|role|client|domain|host)s?\b|"
        r"\b(?:all|every|any)\s+(?:\S+\s+)?users?\b[^.;\n]{0,20}\bnot (?:only|just)\b", re.I)),
)
ACTS = (  # judged on the recommended choice alone: what happens when it is taken
    ("SCOPE", re.compile(r"\bdrop\w*\b[^.;\n]{0,50}\b(?:criteri\w+|scope|items?|AC-\d+|DW-\d+|ticket lines?|orders?|child|children|slices?|dependents|repos?)\b|"
                         r"\bout of scope\b|\b(?:widen|add|extend)\w*\b[^.;\n]{0,20}\bscope\b|\bDONE-WHEN\b|"
                         r"\b(?:leav|mov|defer|postpon|skip)\w*\b[^.;\n]{0,20}\b(?:AC|DW)-\d+[^.;\n]{0,30}\b(?:follow-?up|later|out|another (?:PR|ticket|task))\b|"
                         r"\b(?:defer|postpon|skip)\w*\s+(?:AC|DW)-\d+|"
                         r"\babort\w* the (?:\w+ )?task\b|\b(?:ticket|request|card) (?:does not|doesn't|did not|never) (?:name|ask|mention|want)", re.I)),
    ("SOURCE", re.compile(r"\bstand-?in\b", re.I)),
)
OUTWARD = re.compile(r"\b(?:re)?deploy\w*|\bforce[- ]push\w*|\bdelet\w+[^.;\n]{0,30}\bbranch", re.I)
BACK = re.compile(  # an option that says what is done, not to what: "yes", "delete them", "drop"
    rf"^\W*(?:yes|ok|do (?:it|so|that)|as (?:asked|proposed))\b|^\W*{_LOSE}\W*$|\b(?:it|they)\s+(?:is|are)\s+{_LOSE}|"
    rf"(?:{_LOSE}|\b(?:convert|merg|updat|deploy|push|disabl|grant|us|buy|pay|open|run)\w*)\s+(?:it|them|those|these|both|all)\b", re.I)
NOT_SO = re.compile(  # "no row is lost", "does not delete": says that it does not happen
    rf"\b(?:not|never)\s+(?:be\s+)?{_LOSE}|\b(?:nothing|no\s+(?:\w+\s+)?{_DATA})\s+(?:is|are|was|were|will be|gets?)\s+{_LOSE}|\bwithout\s+{_LOSE}", re.I)
HIGH = re.compile(r"\bHIGH\b|\b[Hh]igh(?=[- ](?:severity|findings?)\b|:|\))")
NO_HIGH = re.compile(r"\b(?:no|not|0|zero|none(?: is| are| of them(?: is| are)?)?|without(?: an?)?)\s+(?:\w+\s+)?HIGH\b|"
                     r"\bHIGH(?:\s+findings?)?\s*(?::\s*(?:0|none|nil)\b|0\b)", re.I)
SHIPS = re.compile(r"\bship\w*\b|\bknown risks?\b|\bopen the PR\b|\bend the task\b|\baccept\w* the (?:branch|head|risk)", re.I)
# What a recommendation on open findings may do without a person: another round, or back to the plan. Anything else leaves them open.
FIXES = re.compile(r"\b(?:one more|another|extension|extra|second|third|further|next)\s+(?:\w+[- ]){0,3}?round\b|\bre-?spec\w*|\bback to the plan\b", re.I)
LEAVES = re.compile(r"\bleft open\b|\bleav\w+|\bstop fixing\b|\b(?:go on|continue|proceed|move on)\b|\bnoted\b|\blisted\b|\bfollow-?ups?\b|"
                    r"\b(?:no|not|without|instead of|skip)\s+(?:an?\s+|the\s+)?(?:one more|another|extension|extra|further|next|re-?spec)", re.I)
# How a recommendation or an answer names an option: `(b)`, `b, because`, `b because`, `option b`, `take (b)`
LEAD = re.compile(r"^\W*(?:(?:i|we)\s+)?(?:recommend(?:ed|ation)?\W+|(?:take|go with|pick|choose)\s+|yes\W+(?:to\s+)?)?(?:"
                  r"\(([a-z])\)(?!\s+(?:is|was|would|costs?|has|looks|seems)\b)|option\s+\(?([a-z])\b\)?|"
                  r"(?<!\()([a-z])(?=\s*(?:[.,:;)\u2014\u2013]|$)|\s+(?:-|because\b|since\b|as\b|so\b|it\b|and\b|then\b)))", re.I)
MORE = re.compile(r"\W*(?:and|then|plus|\+|&)\s+(?:option\s+)?(?:\(([a-z])\)|([a-z])(?!\w))", re.I)
NO_PICK = re.compile(r"^\W*(?:nil|none|n/a|tbd|neither|either|unknown|undecided)\b|\bno (?:\w+ )?recommendation\b|"
                     r"\b(?:cannot|can't|can not|do not|don't|could not|unable to) (?:\w+ )?recommend\b", re.I)


# said before the PRs of a merge request that GitHub refuses until somebody approves them
APPROVAL_FIRST = "needs an approving review first, and GitHub takes none from the PR's own author"


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def _section(text, n):
    m = re.search(rf"^##\s+{n}\b[^\n]*\n(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    return m.group(1).strip() if m else ""


def _kind_in(text):
    m = KIND_WORD.search(_section(text, 2))
    return m.group(0) if m else None


def _plain(text):
    """Without bold and code marks: `**Critical:** `DATA`` reads as `Critical: DATA`."""
    return re.sub(r"[*`]", "", text)


def _options(text):
    """(what stands before the options, {letter: what the option says}): one per line, or in a row."""
    marks = list(re.finditer(r"^[ \t]*-?[ \t]*(?:option\s+)?(?:\(([a-z])\)|([a-z])[.):](?=\s))", text, re.M | re.I))
    row = list(re.finditer(r"(?<!\w)\(([a-z])\)()", text, re.I))
    in_row = len(marks) < 2 and len(row) > len(marks)
    marks = row if in_row else marks
    letters = [(m.group(1) or m.group(2)).lower() for m in marks]
    out = {}
    for k, m in enumerate(marks):
        said = text[m.end():marks[k + 1].start() if k + 1 < len(marks) else len(text)]
        out[letters[k]] = f"{out.get(letters[k], '')} {said}"
    if in_row and len(set(letters)) < len(letters):  # one option speaks of another: where each ends cannot be told
        out = dict.fromkeys(out, text)
    return text[:marks[0].start()] if marks else text, out


def _named(said, options):
    """The letters of the options that `said` names, by letter, else by their words."""
    m = LEAD.match(said)
    if m and m.group(m.lastindex).lower() in options:
        found = {m.group(m.lastindex).lower()}
        while m := MORE.match(said, m.end()):
            found.add(m.group(m.lastindex).lower())
        return found & set(options)
    found = {x.lower() for pair in re.findall(r"\(([a-z])\)|\boption\s+([a-z])\b", said, re.I) for x in pair if x} & set(options)
    if found:
        return found
    flat = lambda t: " ".join(re.findall(r"\w+", t.lower()))  # noqa: E731
    heads = {letter: flat(re.split(r"[:;.,\n]", text.strip(), maxsplit=1)[0]) for letter, text in options.items()}
    return {letter for letter, head in heads.items() if len(head) > 1 and f" {head} " in f" {flat(said)} "}


def _tagged(said):
    """{tag: its words} of an answer to several questions, `D-1: a, D-2: b`; {} when it does not start with a tag."""
    split = re.split(r"\b([DQ]-\d+)\b(?=\s*(?:[:=(\u2192]|->|and\b|&|,)|\s+[a-z]\s*(?:[,.;]|$))", said)  # not "because D-1 needs it"
    return dict(zip(split[1::2], split[2::2])) if len(split) > 1 and not re.search(r"\w", split[0]) else {}


def _pick(said, options):
    """(the letters it recommends, what they do and why), or None: no recommendation that can be read."""
    parts = [x for x in _tagged(said).values() if re.sub(r"\band\b|\W", "", x)] if options else []  # not "D-1 and D-2: a"
    if parts:
        picks = [_pick(x.lstrip(" :=\u2192->"), options) for x in parts]
        names = set().union(*(x[0] for x in picks)) if all(picks) else set()
        return (names, "\n".join([said, *(options[x] for x in sorted(names))])) if names else None
    m = LEAD.match(said)
    led = m and m.group(m.lastindex).lower() in options
    if not said.strip() or not led and NO_PICK.search(said) or not options and m:
        return None
    names = _named(said, options)
    if options and not names:
        return None
    return names, "\n".join([said, *(options[x] for x in sorted(names))])


def _recommended(text):
    """_pick() of an escalation: its section 5, and what section 4 says of the options that it names."""
    said = re.sub(r"\bReply\s+\W?yes\W?\s+to accept\b\.?", "", _plain(_section(text, 5)), flags=re.I).strip()  # the template's words
    before, options = _options(_plain(_section(text, 4)))
    found = _pick(said, options)
    return found if options or not found else (found[0], f"{said}\n{before}")


def _words(text, rules):
    """(code, the words) of the first rule that `text` matches, else None."""
    plain = NO_ACT.sub(" ", NOT_SO.sub(" ", text))
    for code, rule in rules:
        m = rule.search(plain)
        if m:
            return code, f"it says \"{' '.join(m.group(0).split())}\""
    return None


def _does(question, options, pick):
    """_words() of what the recommended choice does, whatever its mark says: the option and its reason, with the question when
    the option only points back at it ("yes", "delete them")."""
    act = "\n".join(options[x] for x in sorted(pick[0])) if options else pick[1]
    text = pick[1]
    other = "".join(sorted(set(options) - pick[0]))
    if other:  # "a, because with (b) or (c) the next save overwrites it": what an option that is not taken would do
        named = rf"(?:options?\s+)?\([{other}]\)"
        text = re.sub(rf"\b(?:with|under)\s+{named}(?:(?:\s*,|\s+(?:or|and))+\s*{named})*,?(?:(?!\b(?:while|but|and|whereas)\b)[^.;,\n])*", " ", text, flags=re.I)
    if not options or BACK.search(act):
        text = f"{act.strip()} {' '.join(question.split())}\n{pick[1]}"
    found = _words(text, CHOICE) or _words(text, ACTS) or _words(text, (("SCOPE", OUTWARD),))
    if not found and re.search(r"\b(?:every|all|any|every\w+|any(?:one|body))\b", act, re.I) and re.search(
            r"\bwho (?:may|can|is allowed|gets? to)\b", question, re.I):
        return "ACCESS", "it opens to all what the question limits"
    return found


def _decisions(path, section):
    """[(D-n, all it says, its question, {letter: option}, _pick())] of the open decisions of a Spec or plan."""
    text = _read(path)
    if text is None:
        return None
    out = []
    for m in re.finditer(r"^([ \t]*)(?:[-+|]|#{3,}|\d+[.)])?[ \t]*\[?(D-\d+)\b(.*(?:\n(?!\1(?:[-+|]|\d+[.)])\s|\1\[?D-\d|#|[ \t]*(?:\n|\Z)).*)*)",
                         re.sub(r"^([ \t]*)\*(?=\s)", r"\1-", _section(text, section) or text, flags=re.M).replace("*", "").replace("`", ""), re.M):
        said = m.group(3)
        rec = re.search(r"\bRecommend(?:ed|ation)?\s*:(.*?)(?=\bCOSTLY:|\bCritical\s*:|\bOptions:|\Z)", said, re.S | re.I)
        rest = said if not rec else said[:rec.start()] + "\n" + said[rec.end():]
        question, options = _options(D_MARK.sub("", rest).split("COSTLY:")[0])
        out.append((m.group(2), said, question, options, _pick(rec.group(1), options) if rec else None))
    return out


def _gate_decisions(path, section, old=False):
    """critical() of the open decisions a Spec or plan stops on. Each is judged by its own `Critical:` mark, COSTLY or not, and a
    mark that says NO against what the choice does is not believed."""
    found = _decisions(path, section)
    if found is None:
        return "NO-RECOMMENDATION", f"{Path(path).name} cannot be read"
    for name, said, question, options, pick in found:
        costly = re.search(r"\bCOSTLY:\s*([A-Z]+)(?::\s*(CRITICAL\b)?)?", said)
        if "LIVE-ACCESS" in said:
            return "SECRETS", f"{name} needs an access only a person has"
        if not pick:
            return "NO-RECOMMENDATION", f"{name} recommends nothing that can be read"
        marks = [(m.group(1).upper(), m.group(2)) for m in D_MARK.finditer(said)]
        for mark, more in marks:
            if mark in CRITICAL:
                return mark, f"{name} is marked Critical: {mark}"
            if mark not in ("NO", "NONE") or more:
                return "NO-RECOMMENDATION", f"the `Critical:` mark of {name} cannot be read"
        code = costly.group(1) if costly and costly.group(1) in CRITICAL else "DATA"
        if costly and (costly.group(1) == "ACCESS" or costly.group(2)):
            return code, f"{name} is COSTLY {costly.group(1)}"
        if old and not marks:
            if "NEEDS-JORGE" in said:
                return "NO-RECOMMENDATION", f"{name} says \"NEEDS-JORGE\""
            continue
        choice = f"{question}\n{pick[1]}"  # not what the options that are not taken would do
        sure = SURE.search(said if costly else choice) or re.search("NEEDS-JORGE", said)
        if sure:
            return (sure.group(1) if sure.lastindex else None) or ("NO-RECOMMENDATION" if "NEEDS" in sure.group(0) else code), f"{name} says \"{sure.group(0)}\""
        does = _does(question, options, pick)
        if does:
            return does[0], f"{name}: {does[1]}"
        if not marks:
            return "NO-RECOMMENDATION", f"{name} has no `Critical:` mark"
    return None


def critical(file, refused=None, old=False):
    """(code of CRITICAL, why) when the question in `file` needs a person's word though a person approved the campaign or
    batch, else None: its recommendation may be taken. In doubt it is a person's: a file that cannot be read or judged, and
    an answer that the worker did not take (`refused`). `old`: the file of a task from before the `Critical:` line. One without
    the line is then judged by what such a file can say: its kind, a NEEDS-JORGE mark and a recommendation."""
    if refused:
        return "NO-RECOMMENDATION", f"the worker did not take the last answer: {refused}"
    path = Path(file or "")
    if path.name in GATES:
        return _gate_decisions(path, GATES[path.name], old)
    text = _read(path) if re.fullmatch(r"esc-\d+\.md", path.name) else None
    kind = _kind_in(text) if text else None
    if not kind:
        return "NO-RECOMMENDATION", f"{path.name or 'the question'} cannot be judged"
    if kind in KIND_CRITICAL:
        return KIND_CRITICAL[kind], f"kind {kind}"
    marks = [(m.group(1).upper(), m.group(2)) for m in MARK.finditer(_plain(_section(text, 2)))]
    for mark, more in marks:
        if mark in CRITICAL:
            return mark, f"marked Critical: {mark}"
        if mark not in ("NO", "NONE") or more:
            return "NO-RECOMMENDATION", "its `Critical:` line cannot be read"
    found, asks, context = _recommended(text), _plain(_section(text, 1)), _plain(_section(text, 3))
    if not found:
        return "NO-RECOMMENDATION", "it recommends nothing that can be read"
    names, pick = found
    options = _options(_plain(_section(text, 4)))[1]
    chosen = "\n".join(options[x] for x in sorted(names)) or pick  # without its reason, which may name what is wrong now
    if kind in ("AUDIT", "REPRO-TEST") and (re.search(r"\baccept", pick, re.I) or re.search(
            r"\bas (?:it )?is\b|\b(?:go on|continue|proceed)\b|\bopen the PR\b", chosen, re.I)):
        return "HIGH", f"it would accept what an {kind} stopped on unseen"
    if not marks and old:
        if "NEEDS-JORGE" in text:
            return "NO-RECOMMENDATION", "it says \"NEEDS-JORGE\""
        return _gate_decisions(path.with_name(GATES[kind][0]), GATES[kind][1], old) if kind in GATES else None
    if not marks:  # a file of 0.54.0 or older, or a worker that left it out
        return "NO-RECOMMENDATION", "it has no `Critical:` line"
    everything = "\n".join((asks, context, pick))
    sure = SURE.search(everything)
    if sure:
        return (sure.group(1) or ("DATA" if "NEEDS" not in sure.group(0) else "NO-RECOMMENDATION")), f"it says \"{sure.group(0)}\""
    # the writer said that nothing critical is in it: the facts of the context may name such words, the choice may not
    found = _does(asks, options, (names, pick))
    if not found and kind in ("HARD-TO-UNDO", "COSTLY"):  # an option may say how, and only the question what is lost
        found = _words(asks, CHOICE)
    if found:
        return found
    if kind in GATES:
        inner = _gate_decisions(path.with_name(GATES[kind][0]), GATES[kind][1], old)
        if inner:
            return inner
    earlier = [t for p in path.parent.glob("esc-*.md") for m in [re.fullmatch(r"esc-(\d+)\.md", p.name)]
               if m and int(m.group(1)) < int(re.search(r"\d+", path.name).group(0)) for t in [_read(p) or ""] if _kind_in(t) == kind]
    retry = lambda t: bool(re.search(r"\bqa\b|integrat", t.split("\n## ", 1)[0], re.I))  # noqa: E731
    if kind in RETRIES and earlier or kind == "LOOP-LIMIT" and retry(text) and any(map(retry, earlier)):
        return "NO-RECOMMENDATION", f"the second {kind}: the first recommendation did not settle it"
    loop = kind in ("FIX-CHAIN", "LOOP-LIMIT")
    act = re.sub(r"\bbecause\b.*?(?=\.\s|\n|\Z)", " ", pick, flags=re.I) if loop else pick  # "another round, because F-1 leaves AC-1 unmet"
    ships = SHIPS.search(act)
    leaves = ships or loop and (LEAVES.search(act) or not FIXES.search(chosen))
    if leaves or loop and earlier and not retry(text):
        if HIGH.search(NO_HIGH.sub(" ", everything)):
            return "HIGH", "a HIGH finding is open"
        if loop and (ships or not retry(text)) and not re.search(r"\b(?:HIGH|MEDIUM|LOW)\b", everything):
            return "HIGH", "it does not say how severe the open findings are"
    return None


def not_recommended(file, words, question=""):
    """Why `words` may not be a choice that nobody but a person makes on `file`, whose question critical() let pass: they
    name an option that it does not recommend, or do something on the critical list. Else None."""
    path, words = Path(file), _plain(words)
    text = _read(path) or ""
    gate = GATES.get(path.name) and (path, GATES[path.name])
    if not gate and _kind_in(text) in GATES:
        name, section = GATES[_kind_in(text)]
        gate = path.with_name(name), section
    known = {name: (asked, options, pick) for name, _, asked, options, pick in (_decisions(*gate) or [] if gate else [])}
    options, pick = (None, None) if gate else (_options(_plain(_section(text, 4)))[1], _recommended(text))
    if pick and options:  # one escalation with several questions
        known = {x: ("", options, (_named(part.lstrip(" :=\u2192->"), options) or pick[0], "")) for x, part in _tagged(_plain(_section(text, 5))).items()}
    said = re.split(r"\b([DQ]-\d+)\b", words)  # "D-1: a, D-2: b"
    parts = [(said[k], said[k + 1].lstrip(" :=\u2192->")) for k in range(1, len(said), 2) if said[k] in known]
    if not parts:
        flat = lambda t: " ".join(re.findall(r"\w+", t.lower()))  # noqa: E731
        on = [x for x in re.findall(r"\b[DQ]-\d+\b", question) if x in known] or [
            x for x, (asked, *_) in known.items() if flat(question) and flat(question) in flat(asked)]
        parts = [(x, words) for x in on or (known if path.name in GATES or not gate else ())]
    judged = [(x, part, known[x][1], known[x][2]) for x, part in parts]
    if path.name not in GATES and (len(said) > 1 or not judged):
        judged = [*judged, ("it", said[0] if judged else words, _options(_plain(_section(text, 4)))[1], _recommended(text))]
    for name, part, options, pick in judged:
        other = _named(part, options) - (pick[0] if pick else set())
        if other:
            return f"{name} does not recommend ({', '.join(sorted(other))})"
    found = _words(words, CHOICE) or _words(words, ACTS) or _words(words, (("SCOPE", OUTWARD),))
    return f"{CRITICAL[found[0]]}: {found[1]}" if found else None


def audience(file, refused=None):
    """`person` or `session`: whose answer the question in `file` needs, once a person approved the campaign or batch."""
    return "person" if critical(file, refused) else "session"


def gave_place(st, now=None):
    """The task waits for an answer for more than FREES_AFTER_S: it takes no place, no weight and none of the machine cap."""
    try:
        since = time.mktime(time.strptime(str(st.get("waiting_since")), "%Y-%m-%d %H:%M"))
    except (ValueError, OverflowError):
        return False
    return st.get("status") == "WAITING-ON-JORGE" and (time.time() if now is None else now) - since > FREES_AFTER_S


def pick_refused(task_dir, words=""):
    """Why a session's own pick, `words`, may not answer what the worker in `task_dir` waits on, else None."""
    import tempo_notify
    for folder, _ in tempo_notify.question_waits(task_dir):
        st = tempo_notify.read_state(folder) or {}
        found = critical(Path(folder) / st["waiting"], st.get("refused")) if st.get("waiting") else None
        if found:
            return f"only a person answers this one ({CRITICAL[found[0]]}: {found[1]}): {Path(folder) / st['waiting']}"
        other = not_recommended(Path(folder) / st["waiting"], words) if st.get("waiting") and words else None
        if other:
            return f"a session takes only what is recommended ({other}): {Path(folder) / st['waiting']}"
    return None


def asked_of(task_dir):
    """`<kind>, <the question>` of what the worker in `task_dir` waits on, one line; "" when nothing can be read."""
    import tempo_notify
    for folder, _ in tempo_notify.question_waits(task_dir):
        name = str((tempo_notify.read_state(folder) or {}).get("waiting") or "")
        text = _read(Path(folder) / name) or ""
        said = " ".join(_section(text, 1).split())[:200] if name.startswith("esc-") else name
        if said:
            return f"{_kind_in(text)}, {said}" if name.startswith("esc-") else said
    return ""


def risks_of(text):
    """[(code, the words)] of a request that may lead to a critical or costly choice: what to ask before the start."""
    plain = NOT_SO.sub(" ", text)
    return [(code, " ".join(m.group(0).split())) for code, rule in (*WORDS, ("SCOPE", OUTWARD)) for m in [rule.search(plain)] if m]


# ---------- the lines ----------

def short_age(seconds):
    m = max(0, int(seconds // 60))
    return f"{m}m" if m < 60 else f"{m // 60}h {m % 60}m" if m < 1440 else f"{m // 1440}d {m % 1440 // 60}h"


def line(i, now=None):
    age = "?" if i.get("since") is None else short_age((time.time() if now is None else now) - i["since"])
    word = "SESSION" if i.get("who") == "session" else "WAITS"
    return "  ".join(x for x in (
        f"{word}: {i.get('id') + ' ' if i.get('id') else ''}{i.get('where')}", age, "from the session that runs it" if word == "SESSION" else f"from {i.get('from') or 'you'}", i.get("what"),
        i.get("file"), f"answer: {i['answer']}  (in {i['in']})" if i.get("answer") else "answer: nothing to run here") if x)


def for_person(items):
    return [i for i in items if i.get("who") != "session"]


def rows(open_asks=None):
    """The list as the stored rows have it, first the one to act on first. It reads nothing else but whether a permission
    prompt is still open, for LOOK_S at most, so a hook can ask for it."""
    out, looked = [], {}
    for a in tempo_state.asks() if open_asks is None else open_asks:
        i = a["item"]
        if a["source"] == "prompt" and prompt_open(i, looked, LOOK_S) is False:
            continue
        if a["source"] == "task" and not i.get("where") and not i.get("under"):  # nothing looked at it since its wait was written
            d = Path(a["dir"])
            i = {"where": f"{d.parent.parent.name}/{d.name}", "what": f"question at {i.get('stage')}",
                 "file": str(d / i["file"]) if i.get("file") else None, "answer": f"/tempo:resume {d.name} <answer>",
                 "in": str(d.parent.parent)}
        if i.get("where"):
            out.append({"kind": a["kind"], **i, "id": a["id"], "since": i.get("since") or a["asked"]})
    return ordered(out)


def ordered(items):
    """What needs a person first, a question or gate before all else, a PR to merge last, then the longest wait first."""
    rank = {"permission": 0, "question": 0, "gate-pr": 0, "blocked": 0, "merge": 2, "pr-conflict": 2}
    return sorted(items, key=lambda i: (i.get("who") == "session", rank.get(i.get("kind"), 1), i.get("since") or time.time()))


def block(items, limit=10):
    """The whole list, for a person who comes back; "" when nothing waits."""
    items = for_person(items)
    if not items:
        return ""
    head = f"{len(items)} thing{'s' if len(items) > 1 else ''} wait{'' if len(items) > 1 else 's'} on you"
    more = [f"and {len(items) - limit} more: /tempo:waiting"] if len(items) > limit else []
    return "\n".join([head, *map(line, items[:limit]), *more])


# ---------- the rows ----------

def sync(body, begun=0.0):
    """Bring the rows in line with tempo_dash.waiting_body's `body`, begun at `begun`, and give each of its items its `id`. A
    row whose source could not be read stays open. Writes only what differs."""
    known = {(a["dir"], a["seq"]) if a["source"] == "task" else a["key"]: a for a in tempo_state.asks(closed=True)}
    keep, write = set(), []
    for i in body["items"]:
        key = tuple(i["task"]) if i.get("task") else i.get("key")
        if key is None or i.get("id"):
            continue
        keep.add(key)
        item = {**{k: i.get(k) for k in ("where", "what", "from", "who", "file", "since", "answer", "in", "pr", "unsure", "told", "muted")}, "under": None}
        a = known.get(key)
        if a and a["state"] != "OPEN" and tempo_state.ask_dismissed(a["key"], a["why"]):
            continue
        if not a or a["state"] != "OPEN" or a["kind"] != i["kind"] or any(a["item"].get(k) != v for k, v in item.items()):
            write.append({"kind": i["kind"], "item": item, "asked": i["since"], **(
                {"dir": i["task"][0], "seq": i["task"][1]} if i.get("task") else {"key": key, "source": i["source"]})})
    if write:
        tempo_state.put_asks(write)
    lost = [str(u["where"]) for u in body["unreadable"]]
    if lost:
        import tempo_dash
        looks = tempo_dash.live_cache()

    def unread(a):
        if a["key"].startswith("pr|") and lost:
            if (looks.get(a["key"][3:]) or {}).get("state") in tempo_dash.CLOSED:
                return False  # GitHub settled it
            # a campaign or a finished task lists it, whichever wrote the row
            return any(w in ("PRs", "stacks") or w.startswith("campaign") or os.path.isabs(w) for w in lost)
        if a["source"] in ("campaign", "fleet"):
            return any(w.startswith(a["source"]) for w in lost)
        return any(w == "tasks" or w == a["item"].get("dir") or os.path.isabs(w) for w in lost)

    for key, a in known.items():
        if a["state"] != "OPEN" or key in keep or a["source"] not in DERIVED or unread(a):
            continue
        if a["source"] != "task":
            tempo_state.change_ask(a["key"], lambda value, state: "CLOSED")
        elif a["item"].get("where") or a["asked"] < begun and not a["item"].get("under"):
            # another item stands for it: its parent's wait, or the campaign that has its answer on the way
            tempo_state.change_ask(a["key"], lambda value, state: value.update(item={**value["item"], "where": None, "under": True}) or "OPEN")
    for i in body["items"]:
        if i.get("settled"):
            tempo_state.change_ask(i["key"], lambda value, state: value.update(why=i["settled"]) or "CLOSED")
    return label(body)


def label(body):
    """Give the items the ids of their rows, and leave out what is settled or a person took off the list (`close`)."""
    known = {(a["dir"], a["seq"]) if a["source"] == "task" else a["key"]: a for a in tempo_state.asks(closed=True)}
    out = []
    for i in body["items"]:
        a = known.get(tuple(i["task"]) if i.get("task") else i.get("key"))
        if i.get("settled") or a and tempo_state.ask_dismissed(a["key"], a["why"]):
            continue
        out.append({**i, "id": a["id"]} if a else i)
    body["items"] = out
    return body


def spawn_sync():
    """Start `sync --alert` detached: a need came up or was settled. TEMPO_NOTIFY=0 leaves it to the scheduled job and the
    list itself. Never raises."""
    if os.environ.get("TEMPO_NOTIFY") == "0":
        return
    args = [sys.executable, str(Path(__file__).resolve()), "sync", "--alert"]
    try:
        if os.environ.get("TEMPO_NOTIFY_SYNC") == "1":
            subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        else:
            tempo_os.spawn(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


# ---------- a session's own questions, and what a hook tells the session ----------

def add(kind, text, recommend=None, campaign=None, node=None, pr=None, blocks=None, repo=None, file=None):
    """Record a question this session asks. Returns its row."""
    said = " ".join((_section(text, 1) or text).split())
    if not said:
        sys.exit("tempo_asks: the question is empty")
    repo = str(Path(repo or os.getcwd()).resolve())
    same = [campaign or repo, node or "", kind, pr or "", said]
    key = "session|" + hashlib.sha256("|".join(same).encode("utf-8")).hexdigest()[:16]
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID") or None
    item = {"where": f"campaign {campaign}" + (f"/{node}" if node else "") if campaign else f"{Path(repo).name} session",
            "what": said[:2000] + (f" (recommended: {recommend})" if recommend else "") + (f" (it blocks {blocks})" if blocks else ""),
            "question": said[:2000], "from": "you", "who": "person", "file": str(Path(file).resolve()) if file else None, "in": repo,
            "pr": pr, "campaign": campaign, "node": node, "session": sid,
            "answer": "in the session that asked" + (f"; when it is closed: claude --resume {sid}" if sid else "")}
    tempo_state.put_asks([{"key": key, "source": "session", "kind": kind, "item": item, "again": True}])
    return next(a for a in tempo_state.asks() if a["key"] == key)


def close(ident, answer=None, why=None):
    """(whether it is closed, what to say)."""
    a = next((a for a in tempo_state.asks(closed=True) if a["id"].lower() == ident.lower()), None)
    if not a:
        return False, f"no ask {ident}"
    if a["state"] != "OPEN":
        return True, f"{a['id']} is closed already"
    if a["source"] in ("task", "campaign", "fleet") and not a["key"].startswith("pr|"):
        return False, f"{a['id']} ends when its wait does; answer it with: {a['item'].get('answer') or '/tempo:waiting'}"
    said = " ".join((answer or why or "closed").split())[:2000]
    tempo_state.change_ask(a["key"], lambda value, state: value.update(why=said, answered=bool(answer)) or "CLOSED")
    return True, f"{a['id']} closed"


def of_campaign(cid):
    """The open questions its session asked for campaign `cid`."""
    return [a for a in tempo_state.asks() if a["source"] == "session" and a["item"].get("campaign") == cid]


def asked_by(session, open_asks):
    return [a for a in open_asks if a["source"] == "session" and session and a["item"].get("session") == session]


# ---------- permission prompts ----------

LOOK_S = 1.5  # seconds a hook may wait for Claude Code's answer
TAIL = 1 << 20  # bytes of a transcript that are read for the call a prompt is about
SUBAGENT_S = 600  # a subagent that wrote nothing for this long before the prompt is not the one that asks
STARTS_AGENT = ("Agent", "Task")  # a call that runs for as long as its subagent, so it says nothing about a prompt
CALL_WORDS = ("command", "file_path", "notebook_path", "url", "description")  # the first of these says what a call does


def claude_sessions(claude=None, config=None, limit=5):
    """{session id: its entry} of the running sessions, by `claude agents --json`; None when that cannot be read. claude: the
    program that the session's hook found, for a caller with another PATH. config: its CLAUDE_CONFIG_DIR."""
    exe = claude if claude and os.path.isfile(claude) else tempo_os.which("claude")
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}
    if config:
        env["CLAUDE_CONFIG_DIR"] = config
    try:
        r = subprocess.run([exe or "", "agents", "--json"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=limit, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return {s["sessionId"]: s for s in json.loads(r.stdout) if s.get("sessionId")} if r.returncode == 0 else None
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        return None


def tool_calls(transcript):
    """({id: (name, what it does)} of the last answer's tool calls without a result, {ids with one}) at a transcript's end."""
    calls, last, ended = {}, None, set()
    try:
        with open(transcript or "", "rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - TAIL))
            lines = f.read().splitlines()
    except OSError:
        return {}, ended
    for text in lines:
        if b'"tool_use"' not in text and b'"tool_result"' not in text:
            continue
        try:
            message = json.loads(text)["message"]
            for part in message["content"]:
                if part.get("type") == "tool_result":
                    ended.add(part["tool_use_id"])
                elif part.get("type") == "tool_use":
                    if message.get("id") != last:
                        calls, last = {}, message.get("id")
                    given = part.get("input") or {}
                    calls[part["id"]] = (part["name"], next((str(given[k]) for k in CALL_WORDS if given.get(k)), ""))
        except (ValueError, KeyError, TypeError, AttributeError):  # half a line, or another format
            continue
    return {k: v for k, v in calls.items() if k not in ended}, ended


def open_calls(transcript, since):
    """({id: (name, what it does)} of the calls a prompt open since `since` can be about, [subagent transcripts they are in]).
    A subagent's calls are only in a transcript of its own; when one has any, the call that started it is left out."""
    calls, logs, found = tool_calls(transcript)[0], [], []
    if transcript:
        for path in (Path(transcript).parent / Path(transcript).stem / "subagents").rglob("agent-*.jsonl"):
            try:
                found.append((path.stat().st_mtime, str(path)))
            except OSError:
                continue
    for wrote, path in sorted(found, reverse=True)[:16]:
        inner = tool_calls(path)[0] if wrote > since - SUBAGENT_S else {}
        inner = {k: v for k, v in inner.items() if v[0] not in STARTS_AGENT}
        if inner:
            logs.append(path)
            calls = {**{k: v for k, v in calls.items() if v[0] not in STARTS_AGENT}, **inner}
    return calls, logs


def ended_calls(item):
    """The calls of `item` that have their result."""
    return {c for path in (item.get("transcript"), *item.get("logs", ())) for c in tool_calls(path)[1]} & set(item.get("calls") or ())


def prompt_item(session, transcript, cwd, since):
    """The list's item of the permission prompt that session `session` shows since `since`."""
    calls, logs = open_calls(transcript, since)
    return {"where": f"{Path(cwd).name} session", "from": "you", "who": "person", "in": cwd, "since": since, "session": session,
            "answer": "allow or refuse it in that session", "transcript": transcript, "logs": logs,
            "calls": sorted(k for k, v in calls.items() if v[0] not in STARTS_AGENT),
            "claude": tempo_os.which("claude"), "config": os.environ.get("CLAUDE_CONFIG_DIR")}


def prompt_open(item, looked=None, limit=5):
    """Whether the session still shows its prompt: False once it was answered or Claude Code does not list the session (it
    ended), None when neither Claude Code nor the transcript tells. looked: what claude_sessions said, kept for the other
    prompts of one look."""
    if item.get("calls") and set(item["calls"]) <= ended_calls(item):
        return False
    looked = {} if looked is None else looked
    of = (item.get("claude"), item.get("config"))
    if of not in looked:
        looked[of] = claude_sessions(*of, limit)
    found = looked[of]
    if found is None:
        return None
    now = found.get(item["session"])
    if now is None:
        return False
    item["name"] = now.get("name")
    return now.get("status") == "waiting" and now.get("waitingFor") != "input needed"  # that is a question of its own


def next_prompt(item):
    """Whether one of the calls of `item` got its result since the last look, so that a prompt that is open now is about another
    one. That call is then no longer of `item`, so this happens once for each at most."""
    done = ended_calls(item)
    item["calls"] = [c for c in item["calls"] if c not in done]
    return bool(done)


def add_prompt(item):
    """Write the prompt of `item` as an ask. Whether it did: not when it was answered, when nothing says that it is open, or
    when a row stands for it already. One session shows one prompt at a time, so a row of an earlier prompt is closed."""
    calls, logs = open_calls(item.get("transcript"), item["since"])
    still = prompt_open(item)
    if still is False or still is None and not (item["calls"] and calls):
        return False
    for a in tempo_state.asks():
        if a["source"] == "prompt" and a["item"].get("session") == item["session"]:
            old = a["item"]
            # by the calls that still wait, since a result may be too far back in the transcript to be found
            wait = {c for path in (old.get("transcript"), *old.get("logs", ())) for c in tool_calls(path)[0]}
            same = old.get("calls") and set(old["calls"]) <= wait or old["since"] >= item["since"]
            if same and prompt_open(old) is not False:
                return False
            tempo_state.change_ask(a["key"], lambda value, state: value.update(why="answered") or "CLOSED")
    import tempo_evidence
    own = {k: v for k, v in calls.items() if k in item["calls"]}
    if not own:  # what it was about first has ended
        item, own = {**item, "logs": logs, "calls": sorted(k for k, v in calls.items() if v[0] not in STARTS_AGENT)}, calls
    said = " or ".join(f"{name}: {what}" if what else name for name, what in own.values())
    said = " ".join(tempo_evidence.redact(tempo_state.shown(said)).split())  # an alert may leave this machine
    item = {**item, "what": "a permission prompt is open" + (f": {said[:200]}{'...' if len(said) > 200 else ''}" if said else "")}
    if item.get("name"):
        item["where"] += f" {item['name']}"
    tempo_state.put_asks([{"key": f"prompt|{item['session']}|{int(item['since'])}", "source": "prompt", "kind": "permission",
                           "item": item, "asked": item["since"]}])
    return True


def near(folder, cwd):
    """Whether a session in `cwd` works on the checkout `folder`: one holds the other."""
    if not folder or not cwd:
        return False
    a, b = Path(folder).resolve(), Path(cwd).resolve()
    return a == b or a in b.parents or b in a.parents


def recorded_open(cwd):
    """The PRs of this repo's tasks that the store records as open: [(url, task)]. No network."""
    out = {}
    for folder, st in tempo_state.tasks():
        if st.get("status") == "DROPPED" or not near(folder.parent.parent, cwd):
            continue
        for e in st.get("prs") or []:
            if isinstance(e, dict) and e.get("url") and e.get("state", "OPEN") not in ("MERGED", "CLOSED"):
                out.setdefault(e["url"], folder.name)
    return list(out.items())


def check(repo, say=print):
    """Ask GitHub now about the PRs recorded_open names."""
    import tempo_dash
    found = recorded_open(repo)
    looks = tempo_dash.live([(url, None) for url, _ in found], ttl=0)
    still = lost = 0
    for url, task in found:
        look = looks.get(url) or {"error": "not read"}
        if look.get("error"):
            lost += 1
            say(f"UNVERIFIED: {url}  {task}  {look['error']}")
        elif look.get("state") == "OPEN":
            still += 1
            say(f"OPEN: {url}  {task}  {', '.join(tempo_dash.pr_trouble(look)) or 'not merged'}")
    say(f"CHECK: {still} of {len(found)} recorded PRs still open" + (f", {lost} not read" if lost else ""))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="tempo_asks.py", description="TEMPO asks: the record behind the waiting list")
    sp = p.add_subparsers(dest="cmd", required=True)
    x = sp.add_parser("add")
    x.add_argument("--kind", required=True)
    given = x.add_mutually_exclusive_group(required=True)
    given.add_argument("--file")
    given.add_argument("--text")
    for name in ("--recommend", "--campaign", "--node", "--pr", "--blocks", "--repo"):
        x.add_argument(name)
    x = sp.add_parser("close")
    x.add_argument("id")
    x.add_argument("--answer")
    x.add_argument("--why")
    sp.add_parser("critical").add_argument("file", nargs="?")
    sp.add_parser("check").add_argument("--repo", default=".")
    sp.add_parser("sync").add_argument("--alert", action="store_true")
    a = p.parse_args(argv)

    def command():
        if a.cmd == "add":
            text = a.text if a.file is None else _read(a.file)
            if text is None:
                sys.exit(f"tempo_asks: {a.file} cannot be read")
            made = add(a.kind, text, a.recommend, a.campaign, a.node, a.pr, a.blocks, a.repo, a.file)
            spawn_sync()
            print(f"ASK: {made['id']}  {made['item']['question']}")
            print(f"Once it is answered: tempo_asks.py close {made['id']} --answer \"<the words>\"")
            return 0
        if a.cmd == "close":
            done, said = close(a.id, a.answer, a.why)
            print(("CLOSED: " if done else "REFUSED: ") + said)
            return 0 if done else 1
        if a.cmd == "critical":
            if not a.file:
                print("\n".join(f"{code}: {what}" for code, what in CRITICAL.items()))
                return 0
            found = critical(a.file)
            print(f"CRITICAL: {found[0]} {CRITICAL[found[0]]} ({found[1]})" if found else "CRITICAL: NO")
            return 3 if found else 0
        if a.cmd == "check":
            return check(a.repo)
        import tempo_dash
        tempo_state.require_import("tasks", "fleet", "campaign", "notify")
        body = tempo_dash.waiting(check=a.alert)
        if a.alert:
            import tempo_notify
            tempo_notify.asks_due()
        print(f"SYNC: {len(body['items'])} open, {len(for_person(body['items']))} on a person")
        return 0

    try:
        return tempo_state.not_imported_exit(command)
    except tempo_state.StoreError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    sys.exit(main())
