#!/usr/bin/env python3
"""TEMPO prompts: write an agent's prompt file from the task's shared facts, so the orchestrator types only what differs.

  tempo_prompt.py common <dir> [--cfg CMD --repo R] [--set NAME=VALUE ...] [--set-file NAME=PATH ...]
      Keeps the task's shared facts in <dir>/prompts/common.json. With --cfg it reads the commands and the QA limits from
      the config itself. Run it once after 1.x of the orchestrator, and again when a fact changes (a new docs line, a
      base moved by a rebase): it changes the named facts and keeps the rest. A value NIL is a fact too.
      The facts a role needs are listed by `roles`; the orchestrator sets those --cfg cannot know.
  tempo_prompt.py make <dir> --role ROLE [--mode MODE] --label L --output PATH [--input PATH ...] [--field NAME=VALUE ...]
                       [--field-file NAME=PATH ...] [--again]
      Writes <dir>/prompts/<L>.md and <dir>/prompts/<L>.json (label, output, prompt: `tempo_state.py agent start <L>=<id>`
      reads it) and prints the one-line prompt to give the Agent tool. --again: a continuation of the same agent
      (orchestrator 2.7.0.1), written to prompts/<L>-<mode>.md with its own fields only.
  tempo_prompt.py roles     the facts each role gets, and the fields each role and mode must be given

An --input that does not exist, a shared fact the role needs and nobody set, a required field left out, or a reviewer lens
with no Mode file entry is an ERROR and nothing is written (exit 2): an agent that lacks one stops half way. Fields are facts, never verdicts (orchestrator 5.2.4).
Standard library only.
"""
import argparse
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_os  # noqa: E402
import tempo_state  # noqa: E402

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
SKILLS = HERE.parents[1]
TEMPLATES = SKILLS / "artifact-templates" / "templates"
MODES_DIR = SKILLS.parent / "modes"

DOCS = ["docs files", "docs line", "docs script"]
RUNS = ["worktree root", "worktree setup", "keep-out paths"]
COMMIT = ["commit rules"]
# role: (shared facts besides language and saved rules, template, runs code)
ROLES = {
    "triage": (["docs files"], "task.md", False),
    "scout": (["docs files"], None, False),
    "architect": (DOCS + ["qa", "typecheck", "lint", "lint_scoped", "rules files"], None, False),
    "investigator": (["docs files"], None, False),
    "reproducer": (DOCS + RUNS + COMMIT + ["test_one"], "repro.md", True),
    "builder": (DOCS + RUNS + COMMIT + ["qa", "test_one", "typecheck", "lint", "lint_scoped"], "work-report.md", True),
    "integrator": (DOCS + RUNS + COMMIT + ["test_one", "typecheck", "build", "lint", "build_scoped", "lint_scoped"], "integration.md", True),
    "reviewer": (DOCS + ["rules files", "test_one"], "raw-findings.md", True),
    "qa": (DOCS + RUNS + ["qa", "test_one", "lint"], "qa.md", True),
}
# (role, mode or None for every mode): fields the caller must give
REQUIRED = {
    ("scout", None): ["lens"],
    ("architect", "SPEC+HANDOFF"): ["lane", "base", "tree", "bars command", "split limits"],
    ("builder", "BUILD"): ["worktree", "branch"],
    ("builder", "FIX"): ["worktree", "branch", "fold fixes", "PR open"],
    ("builder", "PREFLIGHT"): ["task branch"],
    ("integrator", "MERGE"): ["reason", "integrate call", "task branch", "base", "integration worktree"],
    ("integrator", "REBASE"): ["task branch", "old base", "new base", "integration worktree"],
    ("integrator", "UPDATE"): ["task branch", "base branch", "integration worktree"],
    ("reviewer", None): ["lens"],
    ("qa", None): ["head", "integration worktree"],
    ("reproducer", None): ["base", "repro branch", "budget"],
}
MODES = {"architect": ["SPEC", "HANDOFF", "SPEC+HANDOFF", "PLAN", "AMEND"], "builder": ["PREFLIGHT", "BUILD", "FIX"],
         "integrator": ["MERGE", "REBASE", "UPDATE", "START"], "reproducer": ["BUG", "REPRODUCE", "ROOT-CAUSE"],
         "investigator": ["HYPOTHESES", "QUESTIONS"], "qa": ["JOINT", "STANDALONE"]}
OPTIONAL_MODE = {"qa"}  # with no mode the agent file's Procedure is the whole of it
DIFF_LENSES = ("CORRECTNESS", "SECURITY", "SPEC", "ORDER")
# (role, mode, or the reviewer's lens): the files of modes/ the agent reads before anything else, in reading order
MODE_FILES = {
    **{(role, mode): [f"{role}-{mode.lower()}"] for role, modes in MODES.items() for mode in modes},
    ("architect", "SPEC+HANDOFF"): ["architect-spec", "architect-handoff", "architect-spec-handoff"],
    ("reproducer", "BUG"): ["reproducer-bug", "reproducer-reproduce", "reproducer-root-cause"],
    **{("reviewer", lens): ["reviewer-diff"] for lens in DIFF_LENSES},
    **{("reviewer", lens): [f"reviewer-{lens.lower()}"]
       for lens in ("SPEC-PRECHECK", "HIGH-CHECK", "REPRO-CHANGE", "DOCS-DELIVERY")},
}
COMMANDS = ["test_one", "typecheck", "build", "lint", "build_scoped", "lint_scoped"]


def fail(msg):
    print(f"ERROR {msg}", file=sys.stderr)
    sys.exit(2)


def pairs(values, files):
    out = {}
    for v in values:
        name, sep, value = v.partition("=")
        if not sep or not name.strip():
            fail(f"'{v}' is not NAME=VALUE")
        out[name.strip()] = value.strip() or "NIL"
    for v in files:
        name, sep, path = v.partition("=")
        if not sep or not Path(path).is_file():
            fail(f"'{v}' names no file")
        out[name.strip()] = Path(path).read_text(encoding="utf-8").strip() or "NIL"
    return out


def cfg_facts(cfg, repo):
    def call(*args):
        r = subprocess.run([*tempo_os.split(cfg), *args, "--repo", str(repo)], capture_output=True, text=True, encoding="utf-8")
        if r.returncode and not r.stderr.startswith("NIL"):
            fail(f"{' '.join(args)}: {(r.stderr.strip() or r.stdout.strip() or 'no output').splitlines()[-1]}")
        return r
    out = {}
    for name in COMMANDS:
        r = call("cmd", name)
        out[name] = "NIL" if r.returncode else r.stdout.strip()
    r = call("qa")
    limits = re.findall(r"^LIMIT: ([^:]+):", r.stderr, re.M)
    if r.returncode:
        out["qa"] = r.stderr.strip()
    else:
        out["qa"] = r.stdout.strip()
        limits = [x["name"] for x in json.loads(r.stdout).get("limitations") or []]
    out["limits"] = limits
    return out


def load(d):
    try:
        return json.loads((d / "prompts" / "common.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def line(name, value):
    value = str(value)
    if "\n" not in value:
        return f"- {name}: {value}"
    fence = "`" * max(3, 1 + max((len(m) for m in re.findall(r"`+", value)), default=0))
    return f"- {name}:\n{fence}\n{value}\n{fence}"


def lens_of(d, label, fields):
    """The reviewer's lens: the field given, else the one its first prompt holds (a continuation repeats no field)."""
    if "lens" in fields:
        return fields["lens"]
    try:
        first = (d / "prompts" / f"{label}.md").read_text(encoding="utf-8")
    except OSError:
        return None
    found = re.search(r"^- lens: (.+)$", first, re.M)
    return found[1].strip() if found else None


def make(d, a):
    common = load(d)
    facts, template, runs = ROLES[a.role]
    if a.mode and a.role in MODES and a.mode not in MODES[a.role]:
        fail(f"{a.role} has no mode {a.mode}: {', '.join(MODES[a.role])}")
    if a.role in MODES and a.role not in OPTIONAL_MODE and not a.mode:
        fail(f"{a.role} needs --mode: {', '.join(MODES[a.role])}")
    if not re.fullmatch(r"[\w.-]+", a.label):
        fail(f"--label '{a.label}' is not a file name")
    fields = pairs(a.field, a.field_file)
    lenses = [lens for role, lens in MODE_FILES if role == "reviewer"]
    if a.role == "reviewer" and "lens" in fields and fields["lens"] not in lenses:
        fail(f"reviewer has no lens {fields['lens']}: {', '.join(lenses)}")
    if not a.again:
        missing = [f for f in REQUIRED.get((a.role, None), []) + REQUIRED.get((a.role, a.mode), []) if f not in fields]
        if missing:
            fail(f"{a.role}{' ' + a.mode if a.mode else ''} needs --field {', '.join(missing)}")
        unset = [f for f in ["language", *facts] if f not in common]
        if unset:
            fail(f"shared facts not set: {', '.join(unset)} (tempo_prompt.py common <dir> --set NAME=VALUE)")
    inputs = [Path(p).resolve() for p in a.input]
    gone = [str(p) for p in inputs if not p.exists()]
    if gone:
        fail(f"no such input: {', '.join(gone)}")
    output = Path(a.output)
    output = output if output.is_absolute() else d / output
    if d not in output.resolve().parents:
        fail(f"--output {output} is outside the task folder")
    key = lens_of(d, a.label, fields) if a.role == "reviewer" else a.mode
    modes = [MODES_DIR / f"{name}.md" for name in MODE_FILES.get((a.role, key), [])]
    absent = [str(p) for p in modes if not p.is_file()]
    if absent:
        fail(f"no such mode file: {', '.join(absent)}")
    check = " ".join(["python3", shlex.quote(str(SKILLS / "document-standard" / "scripts" / "check_doc.py"))]
                     + (["--limit " + shlex.quote(x) for x in common.get("limits") or []] if "qa" in facts else []))
    L = [f"# {a.label}", "", f"- Task ID: {d.name}", f"- Task folder: {d}"]
    if a.mode:
        L.append(f"- Mode: {a.mode}")
    L += [f"- Mode file: {p}" for p in modes]
    L += [line(k, v) for k, v in fields.items()]
    L.append("- Inputs:" + ("" if inputs else " NIL"))
    L += [f"  - {p}" for p in inputs]
    L.append(f"- Output: {output.resolve()}")
    if a.again:
        path = d / "prompts" / f"{a.label}-{(a.mode or 'again').lower()}.md"
        L.insert(2, "You go on with the task you already have. Everything your first prompt gave you still holds, except what this one changes.\n")
    else:
        path = d / "prompts" / f"{a.label}.md"
        if template and fields.get("lens") not in ("DOCS-DELIVERY", "HIGH-CHECK", "REPRO-CHANGE"):
            L.append(f"- Template: {TEMPLATES / template}")
        elif a.role in ("architect", "investigator"):
            L.append(f"- Templates: {TEMPLATES}")
        L.append(f"- Checker: {check} <file>")
        L.append(f"- Document standard: {SKILLS / 'document-standard' / 'SKILL.md'}")
        if a.role in ("triage", "architect", "qa"):
            L.append(f"- Triage rubric: {SKILLS / 'triage-rubric' / 'SKILL.md'}")
        if a.role in ("reviewer", "architect"):
            L.append(f"- Review rules: {SKILLS / 'review-rules' / 'SKILL.md'}")
        if "docs line" in facts:
            L.append(f"- Docs skill: {SKILLS / 'docs' / 'SKILL.md'}")
        if runs:
            L.append(f"- <run>: python3 {HERE / 'tempo_run.py'} --task {d}")
            L.append(f"- <procs>: python3 {HERE / 'tempo_procs.py'}")
        if a.role in ("reproducer", "integrator", "architect"):
            L.append(f"- Orchestrator scripts: {HERE}")
        L += [line(f, common[f]) for f in facts]
        rules = d.parent / "rules.md"
        L.append(f"- Saved rules: {rules if rules.is_file() else 'NIL'}")
        L.append(f"- Write the prose in {common['language']}; keep the fixed parts document-standard §1.5 lists in English.")
    path.parent.mkdir(exist_ok=True)
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    rec = {"label": a.label, "output": str(output.resolve()), "prompt": str(path)}
    (d / "prompts" / f"{a.label}.json").write_text(json.dumps(rec) + "\n", encoding="utf-8")
    print(f"PROMPT: {path}")
    print(f"START: tempo_state.py agent {d} start {a.label}=<agent id>")
    print(f"SEND: Read {path} first and follow it: it is your whole brief.")
    return 0


def main(argv=None):
    return tempo_state.not_imported_exit(lambda: _main(argv))


def _main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)
    c = sp.add_parser("common")
    c.add_argument("dir")
    c.add_argument("--cfg")
    c.add_argument("--repo")
    c.add_argument("--set", action="append", default=[], metavar="NAME=VALUE")
    c.add_argument("--set-file", action="append", default=[], metavar="NAME=PATH")
    m = sp.add_parser("make")
    m.add_argument("dir")
    m.add_argument("--role", required=True, choices=sorted(ROLES))
    m.add_argument("--mode")
    m.add_argument("--label", required=True)
    m.add_argument("--output", required=True)
    m.add_argument("--input", action="append", default=[])
    m.add_argument("--field", action="append", default=[], metavar="NAME=VALUE")
    m.add_argument("--field-file", action="append", default=[], metavar="NAME=PATH")
    m.add_argument("--again", action="store_true")
    sp.add_parser("roles")
    a = p.parse_args(argv)
    if a.cmd == "roles":
        for role, (facts, _, _) in ROLES.items():
            need = [f"{(mode or 'every mode')}: {', '.join(f)}" for (r, mode), f in REQUIRED.items() if r == role]
            print(f"{role}: facts language, {', '.join(facts)}" + (f" | fields {'; '.join(need)}" if need else ""))
        return 0
    d = Path(a.dir).resolve()
    if not tempo_state.is_task(d):
        fail(f"{d} is not a task folder (no task state)")
    tempo_state.read(d)  # is_task is true for a folder that is not imported: reading it ends the command
    if a.cmd == "make":
        return make(d, a)
    known = {"language", "limits"} | {f for facts, _, _ in ROLES.values() for f in facts}
    new = pairs(a.set, a.set_file)
    odd = sorted(set(new) - (known - {"limits"}))
    if odd:
        fail(f"unknown fact {', '.join(odd)}; the facts are {', '.join(sorted(known - {'limits'}))}")
    if a.cfg and not a.repo:
        fail("--cfg needs --repo")
    common = {**load(d), **(cfg_facts(a.cfg, a.repo) if a.cfg else {}), **new}
    (d / "prompts").mkdir(exist_ok=True)
    (d / "prompts" / "common.json").write_text(json.dumps(common, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    left = sorted(known - {"limits"} - set(common))
    print(f"COMMON: {len(common)} facts" + (f"  NOT SET: {', '.join(left)}" if left else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
