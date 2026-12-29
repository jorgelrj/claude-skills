#!/usr/bin/env python3
"""TEMPO docs: check the project's docs against the code, number, index and merge ADRs, move docs, stamp the index,
acknowledge docs, and stage a task's doc edits of a local home to apply them at merge.

Standard library only, plus git. Only `deliver` and `adr settle` commit. It never edits a doc's prose: only `adr index` (the table
between the index markers), `stamp` (index.md's last line), `move`, `adr merge` and `adr settle` (link targets, citations,
ADR numbers), `ack` (<home>/.acks.json), `stage` (copies in a task folder) and `apply` (a task's staged docs,
3-way merged into the live home) write files.

Usage: tempo_docs.py <command> [--repo R] [--home H] [--adr A] [args]
  --repo R  the repo (default: the working directory). --home H the docs home, repo-relative (default docs).
  --adr A   an ADR folder, repo-relative (default <home>/adr). An absolute --home or --adr inside R is made
            relative; one outside R is exit 2, unless it is a LOCAL folder (below). status, links, stamp, ack
            and deliver take --adr more than once (per-area ADR folders): the first is the default, and stamp, ack
            and deliver take the same folders as status. The adr commands but settle work on one folder: a second --adr is exit 2.
  A LOCAL home (or ADR folder) is one git does not track: under a .tempo folder (.tempo/docs, the default home
  TEMPO's config gives) or gitignored, and holding no tracked file (a committed .tempo/docs is TRACKED: one that a
  .gitignore re-includes, with !.tempo/, .tempo/*, !.tempo/config.yaml and !.tempo/docs/). Its docs
  are read from the disk. It may lie outside R: a task worktree has
  no .tempo/docs, so a task runs --repo <worktree> --home <main checkout>/.tempo/docs. Citations stay relative to
  R: a doc of a home outside R resolves its links from where the home sits in its own checkout. Every command
  prints a LOCAL home's docs (and ADRs) by their path from the home (arch.md, adr/0001-x.md); any other doc
  outside R as its absolute path. A command that does not read git (stage, staged, a workspace's) runs without
  --repo, or with --repo a folder that is not a git repo. A TRACKED home is any other: git tracks it, and doc edits are committed.
  An ADR file is NNNN-title.md or NNNN.md, with an optional ADR prefix (ADR-001-x.md, adr_0001_x.md, ADR-001.md;
  1 to 5 digits, - or _ before the title), or YYYY-MM-DD-title.md. Number 0, any name holding "template", and a
  year-like 19NN-/20NN- name followed by a non-digit (2023-notes.md) in a folder whose other ADRs are not 4 digits
  wide are not ADRs.
  --repo may be a subfolder of a git repo: paths are relative to it. But when --repo is a package of a monorepo
  and the home sits above it (the toplevel's .tempo/docs, in this checkout or the main one), every command works
  from the git toplevel: citations, acks and --since paths are toplevel-relative, and status and links take
  --scope <package path> by default; a relative --adr (and a relative --home the package does not hold) is then
  toplevel-relative, as the config prints them. A package's own home (<package>/.tempo/docs, the config's package layer) is
  addressed with --home <its absolute path> and --repo the toplevel: its citations are toplevel-relative too.

  status [--format text|json] [--docs-file F] [--since C] [--task-dir D] [--scope S] [--workspace W]
      HOME: <abs> EXISTS|MISSING
      INDEX: <abs> MARKED|BUILDING|UNMARKED|MISSING MARKED: index.md holds the stamp line; BUILDING: it holds
                                                    <!-- tempo-docs: building --> (a build not finished)
      STAMP: <sha12> <date> | STAMP: NONE
      STAMP: <sha12> <date> UNKNOWN, using <sha12>|ROOT
                                                    the stamp commit is missing or HEAD does not descend from
                                                    it (a squash-merged branch): STALE and UNCOVERED count
                                                    from the last commit before <date> (ROOT: none, every
                                                    file counts)
      SHALLOW                                       a shallow clone: history is cut, STALE undercounts; a doc
                                                    whose last commit is a boundary commit is NEW
      ADR: <abs> <count> NEXT <number> | ADR: <abs> MISSING NEXT 0001
                                                    one line per --adr folder, the default first
      NEW <doc>                                     a doc with no commit yet: not judged for STALE
      STALE <doc> <- <path>[, <path> ...] (<n> commits)
                                                    paths the doc cites that n commits changed after their
                                                    base. A cited path's base is the latest of: the stamp
                                                    commit (or the UNKNOWN fallback commit), the last commit
                                                    that changed both the doc and the path, the doc's first
                                                    commit. The doc's history follows renames, and a commit
                                                    that only renames it does not count. In a tracked home a
                                                    commit that changes only files of the docs home, an ADR
                                                    folder or .tempo is no change of a cited folder. So a doc edit
                                                    acknowledges only the paths its own commit changed, and
                                                    a new stamp acknowledges every doc.
      GONE <doc> <- <path>                          a cited path git does not track at HEAD that was in the
                                                    tree of any commit that changed the doc
                                                    Acks (<home>/.acks.json, see ack): a (doc, path) pair whose
                                                    ack holds the path's object id at HEAD (a folder: that id, or
                                                    the ids of the files under it) is never STALE, whatever the
                                                    history says (an ack survives a squash merge).
                                                    A LOCAL doc has no history. A cited path is STALE when its ack's
                                                    object id differs from HEAD's (n: the commits that changed it
                                                    after the ack's sha, when HEAD descends from it; when the ack's
                                                    sha is a commit HEAD does not descend from (main acked after a
                                                    task's base, or a squashed branch), only when HEAD changed the
                                                    path after their merge base, n those commits; else after the
                                                    last commit before the ack's date, else every commit), or,
                                                    unacked, when it changed after the stamp floor (the stamp
                                                    commit or its UNKNOWN fallback); GONE when it is not at HEAD and
                                                    its ack holds an object id. With no floor and no cited path
                                                    acked, the local doc is NEW
      UNCOVERED <dir>                               only with a STAMP: a source folder (depth 2 at most)
                                                    added to or changed since the stamp, still at HEAD, that
                                                    no doc cites; 20 at most, then UNCOVERED ... <n> more
      ADR-DUP <number> <file> <file> [...]          two ADR files of one folder share a number (two folders
                                                    may each hold the same number)
      BROKEN <doc>:<line> <target>                  a relative markdown link that does not resolve
      DOCS: OK | DOCS: STALE <n> | DOCS: MISSING    n counts STALE, GONE, ADR-DUP and BROKEN lines;
                                                    MISSING: no docs home
      --since C: each STALE and GONE line ends with ` TASK` when one of its paths (or a cited folder holding a
      changed file) changed in C..HEAD or is changed and not committed (paths relative to --repo); with
      --workspace, --since <repo folder>=<commit>[@<worktree>], once per repo (the folder relative to W; with
      @<worktree>, the worktree holding the task's commits: that repo's citations and diff are read there, at its
      HEAD); then
        TASK-DOCS: <n> EARLIER: <n>                 the TASK STALE+GONE lines, and the other STALE+GONE lines
      json: "task" on each stale and gone entry, task_count, earlier_count. C not a commit: exit 2.
      --task-dir D: a task's staged docs (see stage) stand in for the live ones: a staged new/ copy is judged in
      place of the live doc (a staged new file is a doc too, a staged deletion is not). Every doc of D's acks.txt,
      and every staged copy that differs from its base, is judged from its baseline in D/docs/stage.json (the code
      state at its last stage or stage --ack): a path the baseline holds is current while its object id is the
      baseline's, any other cited path while no commit changed it after the baseline's commit; so a fix round
      after the staging shows its doc STALE again (TASK). Stage the doc again after the code commit it describes:
      that refreshes the baseline and leaves the edited copy as it is. A confirmed doc with no baseline: current.
      --layer repo|package|workspace: which of D's staged layers (see stage). ADR-DUP also
      counts D's staged new ADRs against each other and against the live ones (a staged deletion frees a number).
      --scope S: a package of a monorepo (S its path in the repo, e.g. packages/api): only the docs under <home>/S/,
      the home's top-level docs and the docs outside the home are judged (NEW, STALE, GONE, BROKEN); UNCOVERED
      only for folders in or above S. json: scope.
      --workspace W (in place of --repo): the workspace layer of a multi-repo workspace whose root W is not a git
      repo. Home default <W>/.tempo/docs. A doc cites <repo folder>/<path>: the citation's leading folders that
      hold a .git are the repo, and the path is judged there, as a LOCAL doc (acks keyed by the W-relative path;
      the stamp floor in each repo: the stamp commit when the repo holds it, else the last commit before the stamp
      date; an ack holds each repo's HEAD sha in "repos"). A citation no repo of W holds is not a citation.
      The docs are every *.md under the home and the ADR folders (gitignored files and build or package
      folders left out), plus each file listed in F (docs.txt, one path per line) that lies in the repo.
      A doc cites a path with backticks (`src/api/`, `src/a.ts:12:5`, `app/[id]/page.tsx`) or a markdown
      link, inline or a reference definition `[id]: path` (resolved from the doc's folder, %-decoded). Fenced
      code (closed only by the same character, at least as long; in a list, at any indent), indented code
      outside lists and HTML comments are not read. Paths inside the home, an ADR folder or the doc list are
      not citations. A doc is judged by its commits: an edit not yet committed still shows STALE. A .md file
      under an ADR folder (ADRs, index.md, README.md, subfolders) is never judged STALE or GONE; its citations
      count for UNCOVERED and its links are checked. --format json prints the same data as one object
      (stamp.found false and stamp.base for UNKNOWN; adr the default folder, adrs every folder; shallow
      true|false; home.local true for a LOCAL home).
  adr next --title T [--title T ...] [--task-dir D] [--layer L]
      ADR: <repo-relative path> NUMBER <NNNN>       one line per title, consecutive numbers; creates nothing.
                                                    (an ADR folder outside the repo: its absolute path.)
                                                    --task-dir: the new ADRs D stages (D/docs/new/<ADR folder
                                                    from the home>/) hold their numbers too.
                                                    Width, prefix and separator: the existing files' (most
                                                    common), else 4 digits and none. A date-named folder
                                                    (YYYY-MM-DD-title.md files): today's date in place of the
                                                    number, and no ADR-DUP
  adr list
      <NNNN> <status> <title> <file>                one line per ADR, in number order; then ADR-LIST: <n>
  adr index [--check] [--adopt]
      ADR-INDEX: <abs> <count>                      rewrites the table between <!-- tempo-docs:adr-index -->
                                                    and <!-- /tempo-docs:adr-index --> in <adr>/index.md,
                                                    creating the file (and folder) when missing
      ADR-INDEX: <abs> <count> FOREIGN              without --check on a hand-kept index (as below):
                                                    writes nothing. --adopt appends the markers and the
                                                    table to index.md anyway
      ADR-INDEX: <abs> <count> CURRENT|OUTDATED|FOREIGN
                                                    --check: writes nothing; OUTDATED when the file is
                                                    missing or its table differs from the ADR files;
                                                    FOREIGN when it exists without the index markers, or
                                                    when it is missing and the folder holds a README.md
                                                    (<abs> is then the README): a hand-kept index, do not
                                                    run adr index on it
  adr merge --from <folder> [--dry-run]
      MERGED <old> -> <new> ADR-<old> -> ADR-<new>  each ADR of <folder> (number order, then date-named), moved
                                                    into --adr with the next number as adr next gives it (a
                                                    date-named target: a date-named ADR keeps its date, the
                                                    others take today's). Its `# ADR-N` header takes the new
                                                    number, `Formerly: ADR-<old> in <folder>` goes right under
                                                    the header, and ADR-<old> references to merged siblings in
                                                    the merged files take their new numbers
      LEFT <folder>/index.md                        an index in <folder> is not moved
      RELINKED <file>:<line>                        a markdown link (anywhere in the repo) to a merged file
      REF <file>:<line> <old path>|ADR-<old>        a mention not rewritten: a merged file's path in a tracked
                                                    non-Markdown file, or ADR-<old> outside the merged files
                                                    (ambiguous: the target may hold the same number)
      ADR-MERGE: OK <n> REFS <n>                    --dry-run prints the same and changes nothing. The
                                                    target index is not touched: run adr index after
  adr settle --base B [--order BRANCH ...] [--commit-message M] [--commit-arg X ...]
                                                    the ADR step of an integrate, in the task's worktree (clean): the
                                                    ADRs this task added since B whose number the base or another of
                                                    its own ADRs holds take the next free numbers, and the marked
                                                    index of each folder it touched is rewritten. Takes several
                                                    --adr folders; skips date-named and LOCAL ones
      RENUMBERED <old> -> <new>: the base took <n>|both new in this task, kept the one added first
                                                    the file, its `# ADR-N` header, links that name the old file, and
                                                    ADR-<old> in lines the task added: in every file it changed when
                                                    the base took the number, else only in the files of the order
                                                    (--order, in merge order) that added the ADR
      ADR-REF <file>:<line> ADR-<old>               an added line outside those files that may mean either ADR
      INDEX <folder>/index.md                       rewritten
      ADR-SETTLE: <n renumbered> COMMIT <sha>|NIL   everything changed is one commit
  move --from <path> --to <path> [--dry-run]
      MOVED <from> -> <to>                          per file: git mv (an untracked file: renamed). Exit 2 when
                                                    --to exists, a path is outside the repo, --from or --to is a
                                                    LOCAL folder (git mv cannot move into or out of it), or a moved
                                                    file has uncommitted changes that no earlier move or adr merge
                                                    made (each records the files it renames or edits in
                                                    <git dir>/tempo-docs-touched; stamp clears that list).
                                                    --to may be a tracked .tempo/docs (a .gitignore
                                                    re-includes it: git mv moves into it); an ignored .tempo
                                                    target is refused, the message naming the .gitignore lines
                                                    it needs. .gitignore is never edited
      RELINKED <file>:<line>                        a rewritten markdown link (inline, angled, reference
                                                    definition, image; anchor kept) in a tracked *.md or *.mdx
                                                    file that resolved to a moved path, a link inside a moved
                                                    file to an unmoved path, or a backticked repo-relative
                                                    citation of a moved path
      REF <file>:<line> <old path>                  a mention of the moved path left in a tracked non-Markdown
                                                    text file (code, config): never rewritten
      MOVE: OK <files> <links> REFS <n>             --dry-run prints the same and changes nothing
  move --from <tracked folder or file> --to <local folder> --local [--dry-run]
      MOVED <from> -> <to>                          per file: copied into the LOCAL folder (--to may be absolute,
                                                    outside the repo; it may exist when it holds no file). The
                                                    tracked source is then `git rm -r --cached` (the deletion left
                                                    staged, uncommitted) and its files removed
      RELINKED <file>:<line>                        a rewritten link or backticked citation INSIDE a moved doc
                                                    only
      REF <file>:<line> <old path>                  a mention of the old path in any other tracked file, Markdown
                                                    too: never rewritten (a tracked file must not point into an
                                                    untracked folder)
      EXCLUDED /<path>/                             --to is in the repo and git does not ignore it: the line added
                                                    to the repo's info/exclude
      MOVE: OK <files> <links> REFS <n>             then every moved doc (not an ADR) is acked at HEAD in
                                                    <to>/.acks.json. --dry-run prints the same and changes nothing.
                                                    Exit 2 when --from is local, --to is not, or --to holds a file
  stamp, adr index, move and adr merge keep each file's newline style (LF or CRLF).
  stamp [--sha S] [--docs-file F] [--workspace W]
      STAMP: <sha12> <date>                         writes or replaces index.md's last line
                                                    <!-- tempo-docs: refreshed <sha12> <YYYY-MM-DD> -->
                                                    and drops a <!-- tempo-docs: building --> line
                                                    (S default HEAD, today's date) and clears the
                                                    tempo-docs-touched list. It also acks every doc of the set (as
                                                    ack does, at S; ADRs left out). index.md missing: exit 2.
                                                    --workspace (no --sha): the stamp's sha is 000000000000 (the
                                                    floor in each repo is the stamp date's) and every doc is acked
                                                    at each repo's HEAD
  ack --doc <doc> [--doc ...] [--sha S] [--docs-file F] [--workspace W [--worktree <repo>=<path> ...]]
      ACK <doc> <n paths>                           per doc (its key: the path from the home): records in
                                                    <home>/.acks.json the git object id at S (default HEAD) of
                                                    every live path it cites (a blob or tree id; GONE: S does not
                                                    hold it); a tracked doc's citations are read at S. A doc may be
                                                    given from the home, from the repo or absolute. A delivery that
                                                    edits a tracked doc in a commit of its own (no code) acks it
                                                    there: the history alone keeps counting the code commits. The
                                                    file: {"version": 1, "docs": {"<doc>": <entry>}}, sorted keys,
                                                    2-space indent, newline style kept; tracked with a tracked
                                                    home, untracked with a local one. A tracked doc inside the
                                                    repo: <entry> is {"paths": {"<path>": "<id>"}}, a cited folder
                                                    as {"<file under it>": "<id>"} without
                                                    the files of the docs home, the ADR folders and .tempo (a
                                                    commit of only those changes no cited folder), so two
                                                    branches that ack after changing files far apart merge clean. Any other doc: {"sha":
                                                    "<sha12>", "date": "<S's commit date>", "paths": {"<path>":
                                                    "<id>"}}.
                                                    --workspace: acks at each repo's HEAD, sha "" and "repos":
                                                    {"<repo folder>": "<its HEAD sha12>"}. --worktree <repo
                                                    folder>=<worktree path> (repeatable, with --workspace): that
                                                    repo's citations are read in the worktree holding the task's
                                                    work, at its HEAD (sha and object ids), as status --since
                                                    <repo>=<commit>@<worktree> judges them
      ACKS: <n>
  stage --task-dir D [--doc <doc> ...] [--new] [--ack <doc> ...] [--delete <doc> ...] [--workspace W
        [--worktree <repo>=<path> ...]] [--layer repo|package|workspace]
      A task never edits a LOCAL home: it stages its doc changes in D/docs and they land at merge (apply). <doc>:
      a doc of the home, given from the home, from the repo or absolute; it is keyed by its path from the home.
      STAGED <abs path of D/docs/new/<doc>>         --doc: the first time, the live doc is copied to
                                                    D/docs/base/<doc> and D/docs/new/<doc> (--new: a new doc: no
                                                    base, an empty new/ file, folders made); again: nothing
                                                    changes but the baseline. Edit that copy. A doc not in the home
                                                    without --new: exit 2. A staged deletion of it is dropped
      ACK-STAGED <doc>                              --ack: the doc was checked and needs no edit (D/docs/acks.txt)
      DELETE-STAGED <doc>                           --delete: the doc goes at merge (D/docs/deleted.txt; a copy
                                                    staged before is dropped; the live doc is kept as its base)
      --doc and --ack (re)record the doc's baseline in D/docs/stage.json ({"version": 1, "docs": {"<doc>": an ack
      entry at HEAD of --repo, citations read from the staged copy}}): status --task-dir judges it from there.
      Staging a doc again only refreshes its baseline: the copy, edited or not, is kept. With --workspace, a repo
      whose task work sits in a worktree takes --worktree <repo folder>=<worktree path> (repeatable): its baseline
      is that worktree's HEAD, the one status --since <repo>=<commit>@<worktree> compares against.
      --layer: each docs layer stages in its own folder of D, so a package doc and a root doc of one name never
      share a copy: docs/ for the repo's home (the default), docs-package/ for a package's own home,
      docs-workspace/ for the workspace layer (the default with --workspace; a workspace task stages there in the
      parent task folder: pass --workspace or --layer workspace). staged, status --task-dir, adr next --task-dir
      and apply take the same --layer.
  deliver --apply F [--apply F ...] --bars CMD --message M [--ack-message M] [--commit-arg X ...]
          [--task-dir D [--layer L] [--workspace W [--worktree <repo>=<path> ...]]]
      Lands what the doc checks of a docs delivery wrote (docs skill 7.7.2), one file F per doc: a line
      `DOC: <doc>`, then the FILE / ANCHOR / REPLACE-WITH / WHY blocks, or `DOCS: no updates required`. Each ANCHOR is
      replaced as a whole line (an empty REPLACE-WITH removes it). TRACKED home: the edits are committed in --repo (a clean tree, the integration
      worktree) as M, then every doc is acked at that commit and .acks.json committed as the ack message
      (default `docs: confirm docs current`). LOCAL home (--task-dir): the edits go to the staged copies, the
      other docs to acks.txt, and nothing is committed.
      DELIVERED <doc> <n edits>
      CONFIRMED <doc>                               no updates required: acked only
      FALLBACK <doc>: <why>                         nothing of this doc was applied or acked: a builder's work. An
                                                    anchor that is not exactly one line of the doc, `append to`, a
                                                    new ADR or an ADR edit, a MORE: line, or a file not in this form
      ALREADY <doc>                                 F ends with the APPLIED: line an earlier deliver wrote into it:
                                                    skipped, so a lost session can run the same call again
      DELIVER: OK <n> CONFIRMED <n> FALLBACK <n>[  HEAD: <sha>]
      CMD is `<cfg> bars --repo <repo>`: it is asked with --paths <the docs>, and anything but BARS: NONE is exit 2
      before a file changes.
  staged --task-dir D [--diff] [--layer L]
      STAGED <doc> NEW|CHANGED|UNCHANGED            per staged copy (NEW: no base)
      DELETE <doc>                                  per staged deletion
      ACK <doc>                                     per acks.txt doc
      STAGED: <n>                                   n counts the lines above. --diff: after each NEW or CHANGED
                                                    line (and each DELETE), the unified diff base -> new
  apply --task-dir D [--sha S] [--dry-run] [--workspace W] [--layer L] [--keep-changed] [--resolved <doc> ...]
      Lands D's staged docs in the live home (--repo: the main checkout; S: the commit the docs now describe,
      normally the merge commit, default HEAD; --home and --adr may be absolute). An UNCHANGED copy is skipped;
      an applied copy becomes its own base, so a copy staged or edited after an apply (a follow-up PR of the
      task) is applied by the next one, and each version once.
      RESOLVED <doc>                                --resolved: a conflicted doc Jorge merged by hand: acked at S,
                                                    its staged version never retried (a deletion: never retried)
      CONFLICT-KNOWN <doc> <abs path>|live doc gone|live doc changed
                                                    a conflict an earlier apply reported, whose staged copy and live
                                                    doc are unchanged since: not retried, and not counted against
                                                    ALREADY (nor in APPLY:'s CONFLICT count)
      SKIPPED <doc> empty                           a --new copy never written
      SKIPPED <doc> changed in your checkout <abs path>
                                                    --keep-changed: the live doc is neither the copy the task started
                                                    from nor what an apply last wrote, so the person changed it (or
                                                    made it). It is left alone, the task's copy too (the path); an
                                                    apply without --keep-changed merges the two. Listed in
                                                    applied.json's "skipped" until then
      --workspace (in place of --repo, no --sha): the workspace layer; each citation is acked at the HEAD of the
      repo that holds it.
      RENUMBERED <old doc> -> <new doc>             a staged new ADR whose number the live folder already holds
                                                    takes the next free number: its file name, its `# ADR-N`
                                                    header, and each ADR-N and file name on the lines the task
                                                    added to its other staged docs are rewritten
      APPLIED <doc>                                 a 3-way merge (git merge-file) of base -> new into the live
                                                    doc; a new doc is copied (merged against an empty base when
                                                    the live home holds one already)
      CONFLICT <doc> <abs path>                     the merge conflicts: the live doc is not written; the merged
                                                    text with conflict markers goes to D/docs/conflict/<doc>
      CONFLICT <doc> live doc gone                  the doc had a base and the live home no longer holds it (the
                                                    task's copy goes to D/docs/conflict/<doc>)
      DELETED <doc>                                 a staged deletion
      CONFLICT <doc> live doc changed               a staged deletion of a doc the live home changed since: kept
      ADR-INDEX: <abs> <count>[ FOREIGN]            adr index, for each ADR folder that got or lost an ADR
      ACKED <doc>                                   ack at S of each applied doc and each acks.txt doc (not an ADR)
      APPLY: OK <n> CONFLICT <n>                    n: APPLIED and DELETED lines; CONFLICT lines. Writes
                                                    D/docs/applied.json ({"sha", "date", "applied", "conflicts",
                                                    "renumbered", "deleted", "acks": {doc: the baseline acked},
                                                    "conflict_versions": {doc: {version, doc, path}}, "resolved"}).
                                                    With nothing new since the last apply (no changed copy, no
                                                    pending deletion, no acks.txt doc confirmed again, no
                                                    --resolved; known conflicts aside):
                                                    APPLY: ALREADY <date>, nothing changes. Exit 0 with conflicts
                                                    too. --dry-run prints the same and writes nothing
  links [--docs-file F] [--scope S]                 --scope as status
      BROKEN <doc>:<line> <target> ...  then  LINKS: OK | LINKS: BROKEN <n>
  adr merge refuses a LOCAL folder, source or target, like move.

Exit 0 ok (findings included), 2 usage or IO error (an `ERROR: <reason>` line on stderr).
"""
import argparse
import contextlib
import datetime
import difflib
import hashlib
import io
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from urllib.parse import quote, unquote
from collections import Counter
from pathlib import Path

for _s in (sys.stdout, sys.stderr):  # paths and ADR titles may hold any character; a cp1252 console cannot
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

MARKER_RE = re.compile(r"<!--\s*tempo-docs:\s*refreshed\s+([0-9a-fA-F]{7,40})\s+(\d{4}-\d{2}-\d{2})\s*-->")
BUILDING_RE = re.compile(r"<!--\s*tempo-docs:\s*building\s*-->")
IDX_OPEN = "<!-- tempo-docs:adr-index -->"
IDX_CLOSE = "<!-- /tempo-docs:adr-index -->"
ADR_NUM_RE = re.compile(r"(?i)^((?:adr[-_]?)?)(\d{1,5})(?:([-_]).+)?\.md$")
YEAR_RE = re.compile(r"^(?:19|20)\d\d-\D")
ADR_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-.+\.md$")
ADR_REF_RE = re.compile(r"\bADR[-\s]?(\d{1,5})\b")
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
LIST_RE = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:\s|$)")
TICK_RE = re.compile(r"`([^`\n]+)`")
LINK_RE = re.compile(r"!?\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|((?:[^()\s<>]|\([^()\s]*\))+))"
                     r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^)\n]*\)))?\s*\)")
REFDEF_RE = re.compile(r"^ {0,3}\[(?!\^)[^\]\n]+\]:[ \t]*(?:<([^>\n]+)>|(\S+))")
LINE_SUFFIX_RE = re.compile(r"(?::L?\d+(?::\d+)?(?:-L?\d+(?::\d+)?)?|#L\d+(?:-L\d+)?)$")
SKIP_DIRS = {".tempo", ".git", "node_modules", "build", "dist", "out", "target", "vendor", ".dart_tool",
             ".gradle", ".idea", ".vscode", "__pycache__", ".venv", "venv", "coverage", ".next", ".nuxt",
             "Pods", ".pytest_cache", ".mypy_cache", "bin", "obj", "tmp"}
DOC_SKIP_DIRS = {".git", ".tempo", "node_modules", "build", "dist", "target", ".dart_tool", ".idea", ".gradle",
                 ".venv", "venv", "__pycache__"}  # same set as tempo_config.py DOC_SKIP_DIRS
MD_EXT = (".md", ".mdx")
UNCOVERED_CAP = 20
DEFAULT_WIDTH = 4
TEXT_MAX = 2_000_000
BINARY_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz", ".tgz", ".jar", ".class",
              ".so", ".dylib", ".dll", ".exe", ".woff", ".woff2", ".ttf", ".otf", ".mp3", ".mp4", ".mov", ".wasm")
TOUCHED = "tempo-docs-touched"
ACKS = ".acks.json"
STAGE = "stage.json"


class Fail(Exception):
    pass


def git(repo, *args, stdin=None):
    """stdout of a git call in `repo`, or None when it fails."""
    r = subprocess.run(["git", "-C", str(repo), "-c", "core.quotePath=false", *args], capture_output=True,
                       input=stdin, text=True, encoding="utf-8", errors="replace")
    return r.stdout if r.returncode == 0 else None


def rel(repo, p):
    return Path(os.path.relpath(Path(p).resolve(), repo)).as_posix()


def inside(child, parent):
    return child == parent or child.startswith(parent + "/")


class Ctx:
    def __init__(self, a):
        self.workspace = getattr(a, "workspace", None)
        if self.workspace and a.repo:
            raise Fail("--workspace is the root: pass --workspace or --repo, not both")
        self.repo = Path(self.workspace or a.repo or os.getcwd()).resolve()
        if not self.repo.is_dir():
            raise Fail(f"repo {self.repo} is not a folder")
        self._local = {}
        self._prefix = None
        self._virtual = False
        self.cache = {}
        self.scope = ""
        self.redirect = {}  # workspace: repo folder -> the worktree holding the task's commits (--since ...@path)
        self.home = self.inner("--home", self.toplevel_rel(a.home) or (".tempo/docs" if self.workspace else "docs"),
                               True)
        self.lift()
        self.adrs = list(dict.fromkeys(self.inner("--adr", x, True) for x in a.adr or ())) or [self.home / "adr"]
        self.adr = self.adrs[0]
        self.index = self.home / "index.md"
        for x in getattr(a, "worktree", None) or ():  # a repo whose task work sits in a worktree: read it there
            if not self.workspace:
                raise Fail("--worktree <repo>=<path> works with --workspace")
            name, eq, path = x.partition("=")
            folder = (self.repo / name.strip("/")).resolve()
            if not eq or not path or not (folder / ".git").exists() or git(path, "rev-parse", "--git-dir") is None:
                raise Fail(f"--worktree {x}: pass <repo folder>=<worktree path>, the folder a repo of {self.repo}")
            self.redirect[rel(self.repo, folder)] = Path(path).resolve()

    def toplevel_rel(self, value):
        """A relative --home given with --repo a package: the package's folder when it exists there, else the
        toplevel's (the config prints home toplevel-relative)."""
        if not value or Path(value).is_absolute() or self.workspace or (self.repo / value).exists() or not self.prefix:
            return value
        top = (git(self.repo, "rev-parse", "--show-toplevel") or "").strip()
        return str(Path(top) / value) if top and (Path(top) / value).exists() else value

    def lift(self):
        """--repo a package of a monorepo and a home that sits above it (the toplevel's .tempo/docs, here or in the
        main checkout): citations, acks and status work from the git toplevel, and --scope defaults to the
        package."""
        pkg = self.prefix.rstrip("/") if not self.workspace else ""
        at = home_position(self.home)
        if not pkg or at is None or inside(at, pkg):
            return
        top = (git(self.repo, "rev-parse", "--show-toplevel") or "").strip()
        if top:  # relative --adr values are read from here on: toplevel-relative, as the config prints them
            self.repo, self._prefix, self.scope = Path(top).resolve(), "", pkg

    @property
    def prefix(self):
        """The repo's path inside its git repo ("" at the top, "app/" for a subfolder)."""
        if self._prefix is None:
            self._prefix = (git(self.repo, "rev-parse", "--show-prefix") or "").strip()
        return self._prefix

    def inner(self, flag, value, local_ok=False):
        """A path inside the repo: repo-relative, or absolute inside --repo. local_ok: an absolute path outside the
        repo is also taken when it is a LOCAL folder (git does not track it: under .tempo/, or gitignored)."""
        p = Path(value)
        p = (p if p.is_absolute() else self.repo / p).resolve()
        if not inside(p.as_posix(), self.repo.as_posix()) and not (local_ok and self.local(p)):
            raise Fail(f"{flag} {value} is outside the repo {self.repo}; pass it repo-relative "
                       "(an outside folder must be local: under .tempo/ or gitignored)")
        return p

    def local(self, p):
        """True for a folder git does not track: under a .tempo folder, or gitignored in its own repo."""
        if p not in self._local:
            self._local[p] = is_local(p)
        return self._local[p]

    @property
    def home_local(self):
        return self.local(self.home)

    def outside(self, p):
        return not inside(Path(p).as_posix(), self.repo.as_posix())

    def label(self, p):
        """A doc as status prints it: a LOCAL home's from the home; else repo-relative, or absolute outside it."""
        if self.home_local and inside(Path(p).as_posix(), self.home.as_posix()) and Path(p) != self.home:
            return self.key(p)
        return str(p) if self.outside(p) else rel(self.repo, p)

    def key(self, p):
        """A doc's key in .acks.json and in a task's staged docs: its path from the home."""
        return Path(os.path.relpath(p, self.home)).as_posix()

    def vrel(self, p):
        """A doc's repo-relative path for its citations. A doc of a home outside the repo (a main checkout's
        .tempo/docs read from a task worktree) sits where the home sits in its own checkout."""
        if not self.outside(p):
            return rel(self.repo, p)
        if self._virtual is False:
            top = (git(self.home if self.home.is_dir() else self.home.parent, "rev-parse", "--show-toplevel")
                   or "").strip()
            self._virtual = None
            if top and inside(self.home.as_posix(), Path(top).resolve().as_posix()):
                at = Path(os.path.relpath(self.home, Path(top).resolve())).as_posix()
                self._virtual = posixpath.normpath(posixpath.relpath(at, self.prefix.rstrip("/") or "."))
        if self._virtual and inside(p.as_posix(), self.home.as_posix()):
            return posixpath.normpath(posixpath.join(self._virtual, self.key(p)))
        return Path(os.path.relpath(p, self.repo)).as_posix()


def existing(p):
    """p's nearest folder that exists (p itself when it is one)."""
    anc = Path(p)
    while not anc.exists() and anc != anc.parent:
        anc = anc.parent
    return anc.parent if anc.is_file() else anc


def is_local(p):
    """A folder (or file) git does not track: one under a .tempo folder, or one its own repo ignores, that holds no
    tracked file (a committed .tempo/docs is a TRACKED home)."""
    p = Path(p)
    anc = existing(p)
    if ".tempo" not in p.parts and subprocess.run(["git", "-C", str(anc), "check-ignore", "-q", "--", str(p)],
                                                  capture_output=True).returncode != 0:
        return False
    return not (git(anc, "ls-files", "-z", "--", str(p)) or "").strip("\0")


def tracked_target(ctx, p):
    """True for a move target under a .tempo folder that git does not ignore (a .gitignore re-includes it): a file
    inside it is probed, as a folder rule such as !.tempo/docs/ matches only a folder that exists."""
    p = Path(p)
    if not inside(p.as_posix(), ctx.repo.as_posix()) or ".tempo" not in Path(rel(ctx.repo, p)).parts:
        return False
    r = subprocess.run(["git", "-C", str(ctx.repo), "check-ignore", "-q", "--", str(p / "index.md")],
                       capture_output=True)
    return r.returncode == 1


def home_position(home):
    """The home's path from its own git toplevel, or None when no git repo holds it."""
    top = (git(existing(home), "rev-parse", "--show-toplevel") or "").strip()
    if not top or not inside(Path(home).as_posix(), Path(top).resolve().as_posix()):
        return None
    return Path(os.path.relpath(home, Path(top).resolve())).as_posix()


def one_adr(a):
    if len(a.adr or ()) > 1:
        raise Fail("this command works on one ADR folder: pass --adr once")


def read_nl(path):
    """(text with \\n newlines, the file's newline)."""
    raw = path.read_bytes().decode("utf-8", errors="replace")
    return raw.replace("\r\n", "\n"), "\r\n" if "\r\n" in raw else "\n"


def write_nl(path, text, nl):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text.replace("\n", nl))


# ---------- ADRs ----------

def adr_files(folder):
    """(dated, [(number int, label str, path)]): numbered files by number then name, then date-named files
    (YYYY-MM-DD-title.md, label the date) by name. dated: the folder is date-named (more dated than numbered
    files): no numbering and no ADR-DUP."""
    if not folder.is_dir():
        return False, []
    nums, dates = [], []
    for p in folder.iterdir():
        if not p.is_file() or "template" in p.name.lower():
            continue
        m = ADR_DATE_RE.match(p.name)
        if m:
            dates.append((0, m.group(1), p))
            continue
        m = ADR_NUM_RE.match(p.name)
        if m and int(m.group(2)):
            nums.append((int(m.group(2)), m.group(2), p))
    years = [t for t in nums if YEAR_RE.match(t[2].name)]
    others = [t[0] for t in nums if t not in years]
    # 2023-notes.md beside 001-x.md or 0001-x.md: a note, not ADR 2023. A year-like number is an ADR only
    # when the folder's own sequence comes near it (within 50 of another ADR's number).
    nums = [t for t in nums if t not in years or any(abs(t[0] - n) <= 50 for n in others)]
    nums.sort(key=lambda t: (t[0], t[2].name))
    dates.sort(key=lambda t: t[2].name)
    return len(dates) > len(nums), nums + dates


def adr_numbered(files):
    return [f for f in files if not ADR_DATE_RE.match(f[2].name)]


def most_common(values, default):
    counts = Counter(values)
    if not counts:
        return default
    top = max(counts.values())
    return max(v for v, c in counts.items() if c == top)


def adr_width(files):
    return most_common([len(d) for _, d, _ in adr_numbered(files)], DEFAULT_WIDTH)


def adr_style(files):
    """(prefix, separator) the folder's numbered files use most, e.g. ("ADR-", "-"); else ("", "-")."""
    ms = [ADR_NUM_RE.match(p.name) for _, _, p in adr_numbered(files)]
    return most_common([(m.group(1), m.group(3) or "-") for m in ms], ("", "-"))


def adr_next(dated, files):
    """Next ADR label: today's date in a date-named folder, else the next number."""
    if dated:
        return datetime.date.today().isoformat()
    nums = adr_numbered(files)
    return str((max(n for n, _, _ in nums) + 1) if nums else 1).zfill(adr_width(files))


def adr_name(dated, files, label, rest):
    """File name for an ADR labelled `label` whose name after the number is `rest` (slug.md; None: no title)."""
    if dated:
        return f"{label}-{rest}"
    prefix, sep = adr_style(files)
    return f"{prefix}{label}{sep}{rest}" if rest else f"{prefix}{label}.md"


def slug(title):
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60].strip("-")
    return s or "decision"


def adr_meta(path):
    """(title, status) from an ADR file; tolerates other ADR formats."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return path.stem, "UNKNOWN"
    title, status = None, None
    for i, line in enumerate(lines):
        s = line.strip()
        if title is None and s.startswith("# "):
            title = re.sub(r"^#\s+(?:ADR[-\s]?\d+\s*[:.\-]\s*)?", "", s).strip()
        if status is None:
            m = re.match(r"^\**\s*Status\s*\**\s*:\s*\**\s*(.+)$", s, re.I)
            if m:
                status = re.split(r"\s+·\s+", m.group(1))[0].strip(" *")
            elif re.match(r"^#{2,}\s+Status\s*$", s, re.I):
                status = next((x.strip(" *") for x in lines[i + 1:] if x.strip()), None)
        if title and status:
            break
    return title or path.stem, status or "UNKNOWN"


def cmd_adr_next(ctx, a):
    one_adr(a)
    dated, files = adr_files(ctx.adr)
    if a.task_dir and not dated:  # a task's staged new ADRs hold their numbers too
        files = files + adr_numbered(adr_files(stage_root(ctx, a) / "new" / ctx.key(ctx.adr))[1])
    label = adr_next(dated, files)
    for t in a.title:
        print(f"ADR: {ctx.label(ctx.adr / adr_name(dated, files, label, slug(t) + '.md'))} NUMBER {label}")
        if not dated:
            label = str(int(label) + 1).zfill(len(label))


def cmd_adr_list(ctx, a):
    one_adr(a)
    _, files = adr_files(ctx.adr)
    for _, label, p in files:
        title, status = adr_meta(p)
        print(f"{label} {status} {title} {ctx.label(p)}")
    print(f"ADR-LIST: {len(files)}")


def has_markers(text):
    return IDX_OPEN in text and IDX_CLOSE in text and text.index(IDX_OPEN) < text.index(IDX_CLOSE)


def cmd_adr_index(ctx, a):
    one_adr(a)
    print(adr_index(ctx.adr, a.check, a.adopt))


def adr_index(folder, check=False, adopt=False):
    """Write (or with check, compare) the ADR table of folder/index.md; returns the ADR-INDEX: line."""
    _, files = adr_files(folder)
    rows = ["| ADR | Title | Status |", "|---|---|---|"]
    esc = lambda s: s.replace("|", "\\|")
    for _, label, p in files:
        title, status = adr_meta(p)
        target = quote(p.name) if re.search(r"[\s()<>|\\%]", p.name) else p.name
        rows.append(f"| [{label}]({target}) | {esc(title)} | {esc(status)} |")
    block = "\n".join([IDX_OPEN, *rows, IDX_CLOSE])
    path = folder / "index.md"
    try:
        if not check:
            folder.mkdir(parents=True, exist_ok=True)
        text, nl = read_nl(path) if path.exists() else (
            "# Architecture decisions\n\n"
            "Generated by `tempo_docs.py adr index`. Do not edit the table by hand.\n\n", "\n")
        if has_markers(text):
            head, rest = text.split(IDX_OPEN, 1)
            tail = rest.split(IDX_CLOSE, 1)[1]
            new = head + block + tail
        else:
            new = text.rstrip("\n") + "\n\n" + block + "\n"
        if check:
            readme = next((x for x in folder.iterdir() if x.name.lower() == "readme.md" and x.is_file()),
                          None) if folder.is_dir() and not path.exists() else None
            if readme:
                return f"ADR-INDEX: {readme} {len(files)} FOREIGN"
            state = ("OUTDATED" if not path.exists() else "FOREIGN" if not has_markers(text)
                     else "CURRENT" if new == text else "OUTDATED")
            return f"ADR-INDEX: {path} {len(files)} {state}"
        foreign = (path.exists() and not has_markers(text)) or (not path.exists() and folder.is_dir() and any(
            x.name.lower() == "readme.md" and x.is_file() for x in folder.iterdir()))
        if foreign and not adopt:
            return f"ADR-INDEX: {path} {len(files)} FOREIGN"
        if new != text or not path.exists():
            write_nl(path, new, nl)
    except OSError as e:
        raise Fail(f"cannot write {path}: {e}")
    return f"ADR-INDEX: {path} {len(files)}"


# ---------- stamp ----------

def read_stamp(ctx):
    if not ctx.index.is_file():
        return None
    m = None
    for m in MARKER_RE.finditer(ctx.index.read_text(encoding="utf-8", errors="replace")):
        pass
    return (m.group(1)[:12].lower(), m.group(2)) if m else None


def cmd_stamp(ctx, a):
    if not ctx.index.is_file():
        raise Fail(f"{ctx.index} is missing; write index.md first")
    if ctx.workspace and a.sha:
        raise Fail("stamp --workspace acks each citation at the HEAD of its repo: drop --sha")
    full = "0" * 12 if ctx.workspace else git(ctx.repo, "rev-parse", "--verify", "--quiet", f"{a.sha or 'HEAD'}^{{commit}}")
    if not full:
        raise Fail(f"{a.sha or 'HEAD'} is not a commit in {ctx.repo}")
    sha, today = full.strip()[:12], datetime.date.today().isoformat()
    text, nl = read_nl(ctx.index)
    kept = [l for l in text.split("\n") if not MARKER_RE.search(l) and not BUILDING_RE.search(l)]
    while kept and not kept[-1].strip():
        kept.pop()
    kept += ["", f"<!-- tempo-docs: refreshed {sha} {today} -->"]
    write_nl(ctx.index, "\n".join(kept) + "\n", nl)
    t = touched_file(ctx)
    if t:
        t.unlink(missing_ok=True)
    write_acks(ctx, [d for d in doc_set(ctx, a.docs_file) if not is_adr(ctx, d)], full.strip(), a.docs_file)
    print(f"STAMP: {sha} {today}")


# ---------- docs and citations ----------

def doc_set(ctx, docs_file):
    """Every *.md under the home and the ADR folders (tracked or untracked, not gitignored, no DOC_SKIP_DIRS
    folder below the home or ADR folder), plus each repo file docs_file lists. A LOCAL home or ADR folder is
    read from the disk (gitignored by design)."""
    found = set()
    roots = [r for r in (ctx.home, *ctx.adrs) if r.is_dir()]
    local = [r for r in roots if ctx.local(r)]
    kept = [r for r in roots if r not in local]
    out = git(ctx.repo, "ls-files", "-co", "--exclude-standard", "-z", "--", *(rel(ctx.repo, r) for r in kept)) \
        if kept else ""
    if out is not None:
        cands = [ctx.repo / f for f in out.split("\0") if f.endswith(".md")]
    else:  # not a git repo
        cands = [p for r in kept for p in r.rglob("*.md")]
    cands += [p for r in local for p in r.rglob("*.md")]
    for p in cands:
        p = p.resolve()
        root = next((r for r in roots if inside(p.as_posix(), r.as_posix())), None)
        below = p.relative_to(root).parts[:-1] if root else Path(rel(ctx.repo, p)).parts[:-1]
        if p.is_file() and not DOC_SKIP_DIRS.intersection(below):
            found.add(p)
    if docs_file:
        try:
            lines = Path(docs_file).read_text(encoding="utf-8").splitlines()
        except OSError as e:
            raise Fail(f"cannot read {docs_file}: {e}")
        for line in lines:
            if not line.strip():
                continue
            p = Path(line.strip())
            p = (p if p.is_absolute() else ctx.repo / p).resolve()
            if p.is_file() and (inside(p.as_posix(), ctx.repo.as_posix()) or inside(p.as_posix(), ctx.home.as_posix())):
                found.add(p)
    return sorted(found)


def prose_lines(text):
    """(line number, line) of prose: fenced code (closed by a fence of the same character, at least as long;
    in a list at any indent), indented code outside lists and HTML comments (over several lines too) left out."""
    fence, in_comment, in_list, prev_blank, prev_code = None, False, False, True, False
    for i, line in enumerate(text.split("\n"), 1):
        if fence:
            m = FENCE_RE.match(line.lstrip() if fence[2] else line)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1] and not m.group(2).strip():
                fence, prev_blank, prev_code = None, True, False
            continue
        if not in_comment:
            m = FENCE_RE.match(line.lstrip() if in_list else line)  # a list item's fence may sit at any indent
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence = (m.group(1)[0], len(m.group(1)), in_list)
                continue
            if line.startswith(("    ", "\t")) and line.strip() and not in_list and (prev_blank or prev_code):
                prev_blank, prev_code = False, True
                continue
        out, rest = [], line
        while rest:
            if in_comment:
                j = rest.find("-->")
                if j < 0:
                    break
                rest, in_comment = rest[j + 3:], False
            else:
                j = rest.find("<!--")
                if j < 0:
                    out.append(rest)
                    break
                out.append(rest[:j])
                rest, in_comment = rest[j + 4:], True
        if not line.strip():
            prev_blank = True
        else:
            if LIST_RE.match(line):
                in_list = True
            elif not line.startswith((" ", "\t")):
                in_list = False
            prev_blank = False
        prev_code = False
        yield i, "".join(out)


def link_spans(line):
    """(start, end, target) of each markdown link destination on a line: inline links and images (the
    target without its angle brackets) and a reference definition `[id]: target`; inline code left out."""
    masked = TICK_RE.sub(lambda m: " " * len(m.group(0)), line)
    out = []
    for m in LINK_RE.finditer(masked):
        g = 1 if m.group(1) is not None else 2
        out.append((m.start(g), m.end(g), m.group(g)))
    m = REFDEF_RE.match(masked)
    if m:
        g = 1 if m.group(1) is not None else 2
        out.append((m.start(g), m.end(g), m.group(g)))
    return out


def link_targets(line):
    """Markdown link targets on a line: (raw target, decoded path without #/?)."""
    return [(t, unquote(t.split("#", 1)[0].split("?", 1)[0]).replace("\\", "/")) for _, _, t in link_spans(line)]


def is_external(t):
    return bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", t)) or t.startswith(("#", "//"))


def clean_path(tok):
    tok = tok.strip().strip("\"'").replace("\\", "/")
    if not tok or re.search(r"\s", tok) or tok.startswith(("/", "~", "-")) or "://" in tok:
        return None
    if re.search(r"[*?<>$|]", tok):
        return None
    tok = LINE_SUFFIX_RE.sub("", tok).split("#", 1)[0]
    tok = tok[2:] if tok.startswith("./") else tok
    tok = tok.rstrip("/").rstrip(",.;:")
    if not tok or tok in (".", "..") or tok.startswith("../"):
        return None
    return posixpath.normpath(tok)


def citations(text, doc_rel):
    """Candidate repo-relative paths a doc cites: backticked (repo-relative) and markdown links."""
    out = set()
    doc_dir = posixpath.dirname(doc_rel)
    for _, line in prose_lines(text):
        for tok in TICK_RE.findall(line):
            p = clean_path(tok)
            if p:
                out.add(p)
        for raw, t in link_targets(line):
            if is_external(raw) or not t:
                continue
            p = posixpath.normpath(t.lstrip("/") if t.startswith("/") else posixpath.join(doc_dir, t))
            if p not in (".", "") and not p.startswith(".."):
                out.add(p.rstrip("/"))
    return out


def broken_links(ctx, docs, text_of=None, staged=None):
    """(doc label, line, target) per relative link that does not resolve. text_of: a doc's text (a task's staged
    copy); staged: a path the task stages counts as there."""
    out = []
    for d in docs:
        text = text_of(d) if text_of else d.read_text(encoding="utf-8", errors="replace")
        for n, line in prose_lines(text):
            for raw, target in link_targets(line):
                if is_external(raw) or not target:
                    continue
                p = (ctx.repo / target.lstrip("/")) if target.startswith("/") else (d.parent / target)
                if not p.exists() and not (staged and staged(p)):
                    out.append((ctx.label(d), n, raw))
    return out


# ---------- status ----------

def tree_listing(folder, rev="HEAD"):
    """(files, dirs) git tracks at rev, relative to folder, or (None, None) when rev is not a commit."""
    out = git(folder, "ls-tree", "-r", "-z", "--name-only", rev)
    if out is None:
        return None, None
    files = {f for f in out.split("\0") if f}
    dirs = set()
    for f in files:
        parts = f.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            dirs.add("/".join(parts[:i]))
    return files, dirs


def tree_paths(ctx, rev="HEAD"):
    """(files, dirs) git tracks at rev, or (None, None) when rev is not a commit."""
    return tree_listing(ctx.repo, rev)


def stamp_base(ctx, stamp):
    """(found, base): the stamp commit when HEAD descends from it, else the last commit before the stamp date
    ("ROOT" when there is none: every file counts as changed)."""
    if (git(ctx.repo, "cat-file", "-e", f"{stamp[0]}^{{commit}}") is not None
            and git(ctx.repo, "merge-base", "--is-ancestor", stamp[0], "HEAD") is not None):
        return True, stamp[0]
    b = (git(ctx.repo, "rev-list", "-1", f"--before={stamp[1]} 00:00:00", "HEAD") or "").strip()
    return False, b[:12] or "ROOT"


def doc_history(ctx, drel):
    """[(sha, pure rename)] of the commits that changed the doc, newest first, following renames."""
    out = git(ctx.repo, "log", "--follow", "--format=%x01%H", "--name-status", "--", drel)
    res = []
    for chunk in (out or "").split("\x01")[1:]:
        lines = [l for l in chunk.splitlines() if l.strip()]
        if lines:
            res.append((lines[0], any(l.split("\t", 1)[0] == "R100" for l in lines[1:])))
    return res


def code_log(ctx, firsts):
    """[(sha, parents, files)] children first, for every commit after the firsts' merge base (a superset of
    each first..HEAD)."""
    mb = (git(ctx.repo, "merge-base", "--octopus", *firsts) or "").strip()
    out = git(ctx.repo, "log", "--no-renames", "--relative", "--topo-order", "--format=%x01%H %P", "--name-only",
              f"{mb}..HEAD" if mb else "HEAD")
    res = []
    for chunk in (out or "").split("\x01")[1:]:
        lines = [l for l in chunk.splitlines() if l.strip()]
        if lines:
            head = lines[0].split()
            res.append((head[0], head[1:], lines[1:]))
    return res


def ever_paths(ctx):
    """Every path (and its parent folders) any commit up to HEAD touched, relative to --repo."""
    out = git(ctx.repo, "log", "--format=", "--name-only", "--no-renames", "--relative", "-z", "HEAD") or ""
    seen = set()
    for p in out.replace("\n", "\0").split("\0"):
        p = p.strip()
        while p and p not in seen:
            seen.add(p)
            p = posixpath.dirname(p)
    return seen


def gone_paths(ctx, queries):
    """{(doc, path)} for each (doc, paths, commits) query whose path is in the tree of one of the commits."""
    if queries:
        ever = ever_paths(ctx)
        queries = [(d, [p for p in ps if p.rstrip("/") in ever], cs) for d, ps, cs in queries]
    asks = [(d, p, f"{c}:{ctx.prefix}{p}") for d, ps, cs in queries for p in ps for c in cs]
    if not asks:
        return set()
    out = (git(ctx.repo, "cat-file", "--batch-check", stdin="".join(f"{x}\n" for _, _, x in asks)) or "")
    return {(d, p) for (d, p, _), r in zip(asks, out.splitlines()) if not r.endswith(" missing")}


def shallow_bounds(ctx):
    """(shallow, the boundary commits of a shallow clone)."""
    if (git(ctx.repo, "rev-parse", "--is-shallow-repository") or "").strip() != "true":
        return False, set()
    p = Path((git(ctx.repo, "rev-parse", "--git-path", "shallow") or "").strip())
    p = p if p.is_absolute() else ctx.repo / p
    try:
        return True, set(p.read_text(encoding="utf-8").split())
    except OSError:
        return True, set()


def left_names(ctx):
    """(the home's stamp file, the folder prefixes citations skip: the docs home, .tempo, each ADR folder),
    repo-relative, resolved once per run."""
    return cached(ctx, ("left", ctx.home, tuple(ctx.adrs)), lambda: (
        rel(ctx.repo, ctx.home / ACKS),
        (rel(ctx.repo, ctx.home), ".tempo", *(rel(ctx.repo, a) for a in ctx.adrs))))


def is_doc_path(ctx, p, doc_rels):
    return p in doc_rels or any(inside(p, x) for x in left_names(ctx)[1])


def left_out(ctx, p):
    """True for a repo-relative path that a tracked doc's cited folder leaves out: the stamp file and what
    citations skip, which change with the docs themselves. It is in no folder record and is no change of one."""
    return p == left_names(ctx)[0] or is_doc_path(ctx, p, ())


def is_adr(ctx, d):
    """Any .md under an ADR folder (ADRs, index.md, README.md, superseded/): never judged."""
    return d.suffix.lower() == ".md" and any(inside(rel(ctx.repo, d), rel(ctx.repo, a)) for a in ctx.adrs)


def adr_info(ctx, folder):
    dated, files = adr_files(folder)
    return {"path": str(folder), "exists": folder.is_dir(), "count": len(files), "next": adr_next(dated, files)}


def stale_docs(ctx, judged, floor):
    """[{doc, paths, commits}] from [(doc, its commits newest first without pure renames, live cited paths)].
    One log of every commit after the docs' first commits, indexed per cited path; a commit counts for a path
    when it changes a file that is not left_out and it is not an ancestor of any of the path's bases (first,
    floor, last commit of the doc and the path; that last one may be a commit of left-out files)."""
    log = code_log(ctx, sorted({real[-1] for _, real, _ in judged}))
    wanted = set().union(*(live for _, _, live in judged))
    touches, changes = {}, {}  # per cited path: every commit under it; those that change a file not left out
    for sha, _, files in log:
        for f in files:
            parts, counts = f.split("/"), not left_out(ctx, f)
            for i in range(1, len(parts) + 1):
                k = "/".join(parts[:i])
                if k in wanted:
                    touches.setdefault(k, set()).add(sha)
                    if counts:
                        changes.setdefault(k, set()).add(sha)
    plans, bases = [], set()
    for drel, real, live in judged:
        for p in sorted(live):
            t = touches.get(p)
            if not t:
                continue
            b = {x for x in (real[-1], floor, next((s for s in real if s in t), None)) if x}
            bases |= b
            plans.append((drel, p, b))
    bit = {b: 1 << i for i, b in enumerate(sorted(bases))}
    anc = {}  # commit -> bits of the bases it is an ancestor of (or is)
    for sha, parents, _ in log:
        m = anc.get(sha, 0) | bit.get(sha, 0)
        anc[sha] = m
        for q in parents:
            anc[q] = anc.get(q, 0) | m
    stale = {}
    for drel, p, b in plans:
        bm = sum(bit[x] for x in b)
        hits = {c for c in changes.get(p, ()) if not anc.get(c, 0) & bm}
        if hits:
            paths, commits = stale.setdefault(drel, (set(), set()))
            paths.add(p)
            commits |= hits
    return [{"doc": d, "paths": sorted(ps), "commits": len(cs)} for d, (ps, cs) in stale.items()]


# ---------- acks, staged docs and local docs ----------

def load_acks(ctx):
    """{doc key: {paths[, sha, date, repos]}} from <home>/.acks.json; {} when there is none."""
    try:
        data = json.loads((ctx.home / ACKS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    docs = data.get("docs") if isinstance(data, dict) else None
    return {k: v for k, v in docs.items() if isinstance(v, dict)} if isinstance(docs, dict) else {}


def save_acks(ctx, docs):
    path = ctx.home / ACKS
    nl = read_nl(path)[1] if path.is_file() else "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_nl(path, json.dumps({"version": 1, "docs": docs}, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                 nl)
    except OSError as e:
        raise Fail(f"cannot write {path}: {e}")


def locate(ctx, c):
    """(git folder, path inside it) of a cited path, or None. In a workspace (--workspace) the citation's leading
    folders that hold a .git are the repo; else the folder is --repo."""
    if not ctx.workspace:
        return ctx.repo, c
    parts = c.split("/")
    for i in range(1, len(parts) + 1):
        d = ctx.repo.joinpath(*parts[:i])
        if (d / ".git").exists():
            return ctx.redirect.get("/".join(parts[:i]), d), "/".join(parts[i:])
    return None


def repo_key(ctx, folder):
    """A workspace repo's folder relative to the root (a redirected worktree maps back to its repo)."""
    back = {v: k for k, v in ctx.redirect.items()}
    return back.get(folder, rel(ctx.repo, folder))


def on_disk(ctx, c):
    """True when the cited path exists on the disk (in a workspace: in the repo, or the worktree, holding it)."""
    loc = locate(ctx, c)
    return bool(loc) and (loc[0] / loc[1]).exists()


def cached(ctx, key, fn):
    if key not in ctx.cache:
        ctx.cache[key] = fn()
    return ctx.cache[key]


def at_rev(ctx, c, rev="HEAD"):
    """True when git tracks the cited path (file or folder) at rev of the repo holding it."""
    loc = locate(ctx, c)
    if not loc:
        return False
    files, dirs = cached(ctx, ("tree", loc[0], rev), lambda: tree_listing(loc[0], rev))
    return files is not None and (not loc[1] or loc[1] in files or loc[1] in dirs)


def object_ids(ctx, rev, cites):
    """{cited path: git object id at rev (a blob or a tree), or None when rev does not hold it}."""
    by_dir = {}
    for c in cites:
        loc = locate(ctx, c)
        if loc:
            by_dir.setdefault(loc[0], []).append((c, loc[1]))
    res = {}
    for d, items in by_dir.items():
        pre = cached(ctx, ("prefix", d), lambda: (git(d, "rev-parse", "--show-prefix") or "").strip())
        out = git(d, "cat-file", "--batch-check", stdin="".join(f"{rev}:{pre}{i}\n" for _, i in items)) or ""
        rows = out.splitlines()
        for n, (c, _) in enumerate(items):
            r = rows[n] if n < len(rows) else " missing"
            res[c] = None if r.endswith((" missing", " ambiguous")) or " " not in r else r.split()[0]
    return res


def folder_files(ctx, c, rev):
    """{file path relative to the cited folder c: object id} of the files git tracks under it at rev, subfolders
    included (a submodule: its commit id); {} when c is no folder there."""
    loc = locate(ctx, c)
    if not loc:
        return {}

    def listing():
        rows = (r.split("\t", 1) for r in (git(loc[0], "ls-tree", "-r", "-z", rev) or "").split("\0") if r)
        return {path: meta.split()[2] for meta, path in rows}
    pre = f"{loc[1]}/" if loc[1] else ""
    files = cached(ctx, ("files", loc[0], rev), listing)
    return {f[len(pre):]: i for f, i in files.items() if f.startswith(pre)}


def tracked_map(ctx, c, files):
    """What a tracked entry records of the cited folder c (files: folder_files): all but the left_out ones."""
    return {f: i for f, i in files.items() if not left_out(ctx, posixpath.join(c, f))}


def ack_base(ctx, folder, ack):
    """(base, mode): the commit an ack counts from in the repo at folder. ancestor: its sha, HEAD descends from it;
    beside: its sha is a commit HEAD does not descend from (acked on another line: main after a task's base, or a
    squashed branch), base the merge base: the ack saw every change up to it; date: the last commit before its date
    (None: every commit counts). A workspace ack holds one sha per repo (repos)."""
    repos = ack.get("repos") if isinstance(ack.get("repos"), dict) else {}
    sha = str(repos.get(repo_key(ctx, folder)) or ack.get("sha") or "") if ctx.workspace else str(ack.get("sha") or "")
    date = str(ack.get("date") or "")

    def find():
        if sha and git(folder, "cat-file", "-e", f"{sha}^{{commit}}") is not None:
            if git(folder, "merge-base", "--is-ancestor", sha, "HEAD") is not None:
                return sha, "ancestor"
            mb = (git(folder, "merge-base", sha, "HEAD") or "").strip()
            if mb:
                return mb, "beside"
        if re.match(r"^\d{4}-\d{2}-\d{2}$", date):
            return (git(folder, "rev-list", "-1", f"--before={date} 00:00:00", "HEAD") or "").strip() or None, "date"
        return None, "date"
    return cached(ctx, ("ackbase", folder, sha, date), find)


def touching(ctx, c, base):
    """The commits after base (None: every commit up to HEAD) that changed the cited path."""
    loc = locate(ctx, c)
    if not loc:
        return set()
    out = cached(ctx, ("log", loc[0], loc[1], base), lambda: git(
        loc[0], "--literal-pathspecs", "log", "--format=%H", f"{base}..HEAD" if base else "HEAD", "--",
        loc[1] or "."))
    return set((out or "").split())


def acked_change(ctx, p, ack):
    """(changed, commits) of an acked cited path whose object id differs from HEAD's. An ack made beside HEAD's
    history (see ack_base) counts only the commits HEAD made after the merge base: none, and the path is current."""
    base, mode = ack_base(ctx, locate(ctx, p)[0], ack)
    cs = touching(ctx, p, base)
    return (bool(cs) if mode == "beside" else True), cs


def judge_local(ctx, cites, live, ack, current, has_floor, floor_of):
    """A local doc (no git history): (new, stale paths, commits, gone paths). A cited path is STALE when its ack's
    object id differs from HEAD's (see acked_change), or, unacked, when it changed after the stamp floor; GONE when
    it is not at HEAD and its ack holds an object id. NEW: no floor and no cited path acked."""
    ap = ack.get("paths") if isinstance(ack.get("paths"), dict) else {}
    if not has_floor and not any(p in ap for p in cites):
        return True, set(), set(), []
    stale, commits = set(), set()
    for p in sorted(live - current):
        if p in ap:
            changed, cs = acked_change(ctx, p, ack)
        else:
            found, f = floor_of(p)
            cs = touching(ctx, p, f) if found else set()
            changed = bool(cs)
        if changed:
            stale.add(p)
            commits |= cs
    gone = [p for p in sorted(cites - live) if ap.get(p) not in (None, "GONE")]
    return False, stale, commits, gone


def judge_baseline(ctx, cites, live, entry, head):
    """A doc the task staged or confirmed (stage.json baseline): (stale paths, commits, gone paths). A path the
    baseline holds is current while its object id is the baseline's; any other cited path while no commit changed
    it after the baseline's commit."""
    bp = entry.get("paths") if isinstance(entry.get("paths"), dict) else {}
    stale, commits = set(), set()
    for p in sorted(live):
        if p in bp and bp[p] == head.get(p):
            continue
        if p in bp:
            changed, cs = acked_change(ctx, p, entry)
        else:
            cs = touching(ctx, p, ack_base(ctx, locate(ctx, p)[0], entry)[0])
            changed = bool(cs)
        if changed:
            stale.add(p)
            commits |= cs
    return stale, commits, [p for p in sorted(cites - live) if bp.get(p) not in (None, "GONE")]


LAYERS = {"repo": "docs", "package": "docs-package", "workspace": "docs-workspace"}


def layer_of(ctx, a):
    """--layer, else workspace with --workspace, else repo."""
    return getattr(a, "layer", None) or ("workspace" if ctx.workspace else "repo")


def stage_root(ctx, a):
    """Where a task stages one layer's docs: <task-dir>/docs (repo), docs-package, docs-workspace."""
    return Path(a.task_dir).resolve() / LAYERS[layer_of(ctx, a)]


def read_stage(ctx, task_dir, layer="repo"):
    """A task's staged docs of one layer (<task-dir>/docs for the repo's home, docs-package, docs-workspace): new
    and base copies by home-relative key, deleted and acked keys, baselines."""
    root = Path(task_dir).resolve() / LAYERS[layer]

    def files(sub):
        d = root / sub
        return {Path(os.path.relpath(p, d)).as_posix(): p for p in sorted(d.rglob("*")) if p.is_file()} \
            if d.is_dir() else {}

    def listed(name):
        try:
            return list(dict.fromkeys(x.strip() for x in (root / name).read_text(encoding="utf-8").splitlines()
                                      if x.strip()))
        except OSError:
            return []
    try:
        baseline = json.loads((root / STAGE).read_text(encoding="utf-8")).get("docs") or {}
    except (OSError, ValueError, AttributeError):
        baseline = {}
    return {"root": root, "new": files("new"), "base": files("base"), "deleted": listed("deleted.txt"),
            "acks": listed("acks.txt"), "baseline": baseline if isinstance(baseline, dict) else {}}


def stage_state(st, k):
    """NEW (no base: a new file), CHANGED or UNCHANGED (the new copy equals the base)."""
    if k not in st["base"]:
        return "NEW"
    return "UNCHANGED" if st["base"][k].read_bytes() == st["new"][k].read_bytes() else "CHANGED"


def since_paths(folder, since):
    """Paths, relative to folder, changed in since..HEAD or not committed yet."""
    if git(folder, "rev-parse", "--verify", "--quiet", f"{since}^{{commit}}") is None:
        raise Fail(f"--since {since} is not a commit in {folder}")
    out = set()
    for args in ((since, "HEAD"), ("HEAD",)):
        out |= set(filter(None, (git(folder, "diff", "--no-renames", "--relative", "--name-only", "-z", *args)
                                 or "").split("\0")))
    return out


def task_paths(ctx, since):
    """The paths the task changed: --since C (one repo), or in a workspace --since <repo folder>=<commit> per
    repo, the paths prefixed with the repo's folder."""
    if not ctx.workspace:
        if len(since) != 1 or "=" in since[0] and git(ctx.repo, "rev-parse", "--verify", "--quiet",
                                                      f"{since[0]}^{{commit}}") is None:
            raise Fail("--since takes one commit with --repo (<repo>=<commit> per repo with --workspace)")
        return since_paths(ctx.repo, since[0])
    out = set()
    for x in since:
        name, commit, where = parse_since(ctx, x)
        out |= {f"{name}/{p}" for p in since_paths(where, commit)}
    return out


def parse_since(ctx, x):
    """(repo folder from the root, commit, the folder to read): --since <repo folder>=<commit>[@<worktree>]. A
    worktree holds the task's commits: that repo's citations are judged there, at its HEAD (ctx.redirect)."""
    name, eq, rest = x.partition("=")
    commit, at, wt = rest.partition("@")
    folder = (ctx.repo / name.strip("/")).resolve()
    if not eq or not commit or not (folder / ".git").exists() or not inside(folder.as_posix(), ctx.repo.as_posix()):
        raise Fail(f"--since {x}: pass <repo folder>=<commit>[@<worktree>], the folder a repo of {ctx.repo}")
    where = Path(wt).resolve() if at else folder
    if at and git(where, "rev-parse", "--git-dir") is None:
        raise Fail(f"--since {x}: {wt} is not a git worktree")
    return rel(ctx.repo, folder), commit, where


def in_scope(ctx, d, scope):
    """--scope: a doc under <home>/<scope>/, a top-level doc of the home, or a doc outside the home."""
    if not scope or not inside(d.as_posix(), ctx.home.as_posix()):
        return True
    k = ctx.key(d)
    return "/" not in k or inside(k, scope)


def status(ctx, a):
    docs_file, since = a.docs_file, getattr(a, "since", None) or []
    scope = (getattr(a, "scope", None) or ctx.scope).strip("/")
    if ctx.workspace:  # a repo whose task commits live in a worktree is judged there
        ctx.redirect = {n: w for n, _, w in map(lambda x: parse_since(ctx, x), since) if w != ctx.repo / n}
    st = read_stage(ctx, a.task_dir, layer_of(ctx, a)) if getattr(a, "task_dir", None) else None
    files_at_head, dirs_at_head = tree_paths(ctx) if not ctx.workspace else (None, None)
    has_head = files_at_head is not None
    docs = set(doc_set(ctx, docs_file))
    texts = {}
    if st:  # the task's staged copies stand in for the live docs
        docs -= {(ctx.home / k).resolve() for k in st["deleted"]}
        for k, p in st["new"].items():
            live = (ctx.home / k).resolve()
            texts[live] = p.read_text(encoding="utf-8", errors="replace")
            if live.suffix.lower() == ".md":
                docs.add(live)
    docs = sorted(docs)
    confirmed = set(st["acks"]) | {k for k in st["new"] if stage_state(st, k) != "UNCHANGED"} if st else set()
    baseline = {k: st["baseline"][k] for k in confirmed if isinstance(st["baseline"].get(k), dict)} if st else {}
    text_of = lambda d: texts[d] if d in texts else d.read_text(encoding="utf-8", errors="replace")
    doc_rels = {ctx.vrel(d) for d in docs}
    stamp = read_stamp(ctx)
    found, base = stamp_base(ctx, stamp) if stamp and has_head else (False, None)
    floor = None  # the stamp commit HEAD descends from, or the UNKNOWN fallback commit
    if base not in (None, "ROOT"):
        floor = (git(ctx.repo, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}") or "").strip() or None
    if ctx.workspace:  # one floor per repo of the workspace: the stamp commit there, else the stamp date's
        has_floor = bool(stamp)
        floor_of = lambda c: (True, ack_base(ctx, locate(ctx, c)[0], {"sha": stamp[0], "date": stamp[1]})[0])
    else:
        has_floor = base is not None
        floor_of = lambda c: (has_floor, floor)
    shallow, bounds = shallow_bounds(ctx) if has_head else (False, set())
    index_text = ctx.index.read_text(encoding="utf-8", errors="replace") if ctx.index.is_file() else None
    adrs = [adr_info(ctx, f) for f in ctx.adrs]
    acks = load_acks(ctx)
    res = {
        "home": {"path": str(ctx.home), "exists": ctx.home.is_dir(), "local": ctx.home_local},
        "index": {"path": str(ctx.index),
                  "state": "MISSING" if index_text is None else "BUILDING" if BUILDING_RE.search(index_text)
                  else "MARKED" if stamp else "UNMARKED"},
        "stamp": {"sha": stamp[0], "date": stamp[1], "found": found, "base": base} if stamp else None,
        "shallow": shallow, "scope": scope,
        "adr": adrs[0], "adrs": adrs,
        "new": [], "stale": [], "gone": [], "uncovered": [], "uncovered_more": 0, "adr_dup": [], "broken": [],
    }

    all_cites, entries = set(), []
    for d in docs:
        drel = ctx.vrel(d)
        cites = {p for p in citations(text_of(d), drel) if not is_doc_path(ctx, p, doc_rels)}
        if ctx.workspace:
            cites = {p for p in cites if locate(ctx, p)}
            tracked = {p for p in cites if at_rev(ctx, p)}
        else:
            tracked = {p for p in cites if p in files_at_head or p in dirs_at_head} if has_head else set()
        live = tracked | {p for p in cites - tracked if on_disk(ctx, p)}
        all_cites |= live
        if is_adr(ctx, d) or not in_scope(ctx, d, scope):  # an ADR is never edited: its citations count for UNCOVERED only
            continue
        entries.append((d, cites, tracked, live, acks.get(ctx.key(d)) or {}))
    paths_of = lambda e: e.get("paths") if isinstance(e.get("paths"), dict) else {}
    head = object_ids(ctx, "HEAD", {p for d, _, _, live, ack in entries for p in live
                                    if p in paths_of(ack) or p in paths_of(baseline.get(ctx.key(d), {}))})
    judged, gone_q = [], []
    for d, cites, tracked, live, ack in entries:
        drel, lab, conf = ctx.vrel(d), ctx.label(d), ctx.key(d) in confirmed
        ap, bl = paths_of(ack), baseline.get(ctx.key(d))
        def covered_at_head(p):
            files = folder_files(ctx, p, "HEAD")  # empty: p is no folder at HEAD
            return bool(files), tracked_map(ctx, p, files)

        def same(p):
            if not isinstance(ap[p], dict):
                return ap[p] == head[p]
            is_folder, files = cached(ctx, ("covered", p), lambda: covered_at_head(p))
            return is_folder and tracked_map(ctx, p, ap[p]) == files
        current = set(live) if conf else {p for p in live if p in ap and head.get(p) and same(p)}
        if bl is not None:  # confirmed by the task: judged from its baseline (stage or stage --ack time) only
            stale, commits, gone = judge_baseline(ctx, cites, live, bl, head)
            current = live - stale
        if ctx.workspace or ctx.outside(d) or (ctx.home_local and inside(d.as_posix(), ctx.home.as_posix())):
            new, stale, commits, gone = ((False, stale, commits, gone) if bl is not None else (False, set(), set(), []))\
                if conf else judge_local(ctx, cites, live, ack, current, has_floor, floor_of)
            if new:
                res["new"].append(lab)
            if stale:
                res["stale"].append({"doc": lab, "paths": sorted(stale), "commits": len(commits)})
            res["gone"] += [{"doc": lab, "path": p} for p in gone]
            continue
        hist = doc_history(ctx, drel) if has_head else []
        if not hist or hist[0][0] in bounds:
            res["new"].append(lab)
            continue
        if bl is not None:
            res["gone"] += [{"doc": lab, "path": p} for p in gone]
        elif cites - tracked and not conf:
            gone_q.append((drel, sorted(cites - tracked), [s for s, _ in hist]))
        judged.append((drel, [s for s, pure in hist if not pure] or [hist[-1][0]], live - current))
    found_gone = gone_paths(ctx, gone_q)
    res["gone"] += [{"doc": d, "path": p} for d, ps, _ in gone_q for p in ps if (d, p) in found_gone]
    by_history = stale_docs(ctx, judged, floor) if judged else []
    res["stale"] += by_history
    res["stale"].sort(key=lambda e: e["doc"])
    if base:
        if base == "ROOT":
            changed = sorted(files_at_head)
        else:
            changed = (git(ctx.repo, "diff", "--no-renames", "--relative", "--diff-filter=d", "--name-only", "-z",
                           base, "HEAD") or "").split("\0")
        keys = set()
        for f in filter(None, changed):
            parts = f.split("/")[:-1]
            if not parts or any(x in SKIP_DIRS for x in parts[:2]):
                continue
            key = "/".join(parts[:2])
            if key not in dirs_at_head or is_doc_path(ctx, key, doc_rels):
                continue
            if scope and not (inside(key, scope) or inside(scope, key)):
                continue
            keys.add(key)
        unc = sorted(k for k in keys
                     if not any(inside(c, k) or inside(k, c) for c in all_cites))
        res["uncovered"] = unc[:UNCOVERED_CAP]
        res["uncovered_more"] = max(0, len(unc) - UNCOVERED_CAP)
    for folder in ctx.adrs:
        dated, files = adr_files(folder)
        if st and inside(folder.as_posix(), ctx.home.as_posix()):  # the task's staged new ADRs, its deletions
            fk = ctx.key(folder)
            files = [f for f in files if ctx.key(f[2].resolve()) not in st["deleted"]]
            files += [(n, lab, folder / p.name) for n, lab, p in adr_files(st["root"] / "new" / fk)[1]
                      if f"{fk}/{p.name}" not in st["base"] and not (folder / p.name).exists()]
        by_num = {}
        for n, digits, p in ([] if dated else adr_numbered(files)):
            by_num.setdefault(n, []).append((digits, ctx.label(p)))
        for n in sorted(by_num):
            if len(by_num[n]) > 1:
                res["adr_dup"].append({"number": by_num[n][0][0], "files": [f for _, f in by_num[n]]})
    staged = (lambda p: inside(p.resolve().as_posix(), ctx.home.as_posix())
              and ctx.key(p.resolve()) in st["new"]) if st else None
    res["broken"] = [{"doc": d, "line": n, "target": t}
                     for d, n, t in broken_links(ctx, [d for d in docs if in_scope(ctx, d, scope)], text_of, staged)]
    count = len(res["stale"]) + len(res["gone"]) + len(res["adr_dup"]) + len(res["broken"])
    res["count"] = count
    res["verdict"] = "MISSING" if not ctx.home.is_dir() else ("STALE" if count else "OK")
    if since:
        changed = task_paths(ctx, since)
        hit = lambda paths, files: any(inside(f, p) for p in paths for f in files)
        covered = [f for f in changed if not left_out(ctx, f)] if by_history else []
        for e in res["stale"]:
            e["task"] = hit(e["paths"], covered if e in by_history else changed)
        for g in res["gone"]:
            g["task"] = hit([g["path"]], changed)
        res["task_count"] = sum(e["task"] for e in res["stale"] + res["gone"])
        res["earlier_count"] = len(res["stale"]) + len(res["gone"]) - res["task_count"]
    return res


def print_status(res):
    h, i = res["home"], res["index"]
    print(f"HOME: {h['path']} {'EXISTS' if h['exists'] else 'MISSING'}")
    print(f"INDEX: {i['path']} {i['state']}")
    st = res["stamp"]
    if not st:
        print("STAMP: NONE")
    elif st["found"]:
        print(f"STAMP: {st['sha']} {st['date']}")
    else:
        print(f"STAMP: {st['sha']} {st['date']} UNKNOWN" + (f", using {st['base']}" if st["base"] else ""))
    if res["shallow"]:
        print("SHALLOW")
    for a in res["adrs"]:
        print(f"ADR: {a['path']} {a['count'] if a['exists'] else 'MISSING'} NEXT {a['next']}")
    task = lambda e: " TASK" if e.get("task") else ""
    for d in res["new"]:
        print(f"NEW {d}")
    for s in res["stale"]:
        print(f"STALE {s['doc']} <- {', '.join(s['paths'])} ({s['commits']} commits){task(s)}")
    for g in res["gone"]:
        print(f"GONE {g['doc']} <- {g['path']}{task(g)}")
    for u in res["uncovered"]:
        print(f"UNCOVERED {u}")
    if res["uncovered_more"]:
        print(f"UNCOVERED ... {res['uncovered_more']} more")
    for d in res["adr_dup"]:
        print(f"ADR-DUP {d['number']} {' '.join(d['files'])}")
    for b in res["broken"]:
        print(f"BROKEN {b['doc']}:{b['line']} {b['target']}")
    v = res["verdict"]
    print("DOCS: OK" if v == "OK" else ("DOCS: MISSING" if v == "MISSING" else f"DOCS: STALE {res['count']}"))
    if "task_count" in res:
        print(f"TASK-DOCS: {res['task_count']} EARLIER: {res['earlier_count']}")


def cmd_status(ctx, a):
    res = status(ctx, a)
    if a.format == "json":
        print(json.dumps(res, indent=2))
    else:
        print_status(res)


def cmd_links(ctx, a):
    scope = (a.scope or ctx.scope).strip("/")
    broken = broken_links(ctx, [d for d in doc_set(ctx, a.docs_file) if in_scope(ctx, d, scope)])
    for d, n, t in broken:
        print(f"BROKEN {d}:{n} {t}")
    print(f"LINKS: BROKEN {len(broken)}" if broken else "LINKS: OK")


# ---------- ack, stage, staged, apply ----------

def doc_path(ctx, value, home_only=False):
    """A doc given home-relative, repo-relative or absolute, as an absolute path. home_only: it must lie in the home."""
    p = Path(value)
    if p.is_absolute():
        p = p.resolve()
    else:
        cand, at_home = (ctx.repo / p).resolve(), (ctx.home / p).resolve()
        homed = inside(cand.as_posix(), ctx.home.as_posix()) and cand != ctx.home
        p = cand if homed or (not home_only and cand.exists() and not at_home.exists()) else at_home
    if home_only and (not inside(p.as_posix(), ctx.home.as_posix()) or p == ctx.home):
        raise Fail(f"{value} is not a doc of the home {ctx.home}")
    return p


def ack_entries(ctx, docs, rev, docs_file=None, texts=None):
    """{doc key: {sha, date, paths[, repos]}}: for each doc, the object id at rev of every live path it cites (GONE:
    a path rev does not hold that is on the disk). A tracked doc's citations are read at rev. A workspace
    (--workspace) acks at each repo's HEAD: sha "", repos {repo folder: its HEAD sha12}. No git: sha "", no path.
    A tracked doc inside the repo (no staged text, no local home) gets {paths} alone, a cited folder as
    tracked_map: no line of the committed stamp file changes unless what it records did."""
    if not docs:
        return {}
    sha, date, full = "", datetime.date.today().isoformat(), None
    if not ctx.workspace:
        full = (git(ctx.repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}") or "").strip()
        if not full and git(ctx.repo, "rev-parse", "--git-dir") is not None:
            raise Fail(f"{rev} is not a commit in {ctx.repo}")
        if full:
            sha = full[:12]
            date = (git(ctx.repo, "show", "-s", "--format=%cs", full) or "").strip() or date
    rev = full or "HEAD"
    doc_rels = {ctx.vrel(d) for d in set(doc_set(ctx, docs_file)) | set(docs)}
    out = {}
    for d in docs:
        local = ctx.home_local and inside(d.as_posix(), ctx.home.as_posix())
        tracked = bool(full) and not ctx.workspace and texts is None and not ctx.outside(d) and not local
        text = (texts or {}).get(d)
        if text is None and full and not ctx.outside(d) and not local:
            text = git(ctx.repo, "show", f"{full}:{ctx.prefix}{rel(ctx.repo, d)}")
        text = text if text is not None else d.read_text(encoding="utf-8", errors="replace")
        cites = {p for p in citations(text, ctx.vrel(d)) if not is_doc_path(ctx, p, doc_rels)}
        if ctx.workspace:
            cites = {p for p in cites if locate(ctx, p)}
        elif not full:
            cites = set()
        live = sorted(p for p in cites if at_rev(ctx, p, rev) or on_disk(ctx, p))
        ids = object_ids(ctx, rev, live)
        paths = {p: ids.get(p) or "GONE" for p in live}
        if tracked:
            found = {p: folder_files(ctx, p, rev) for p in paths}  # empty: a file, or not at rev
            e = {"paths": {p: tracked_map(ctx, p, found[p]) if found[p] else i for p, i in paths.items()}}
        else:
            e = {"sha": sha, "date": date, "paths": paths}
        if ctx.workspace:
            e["repos"] = {repo_key(ctx, f): (git(f, "rev-parse", "HEAD") or "").strip()[:12]
                          for f in sorted({locate(ctx, p)[0] for p in live})}
        out[ctx.key(d)] = e
    return out


def write_acks(ctx, docs, rev, docs_file=None, texts=None):
    """Record ack_entries in <home>/.acks.json. Returns [(doc key, n paths)]."""
    entries = ack_entries(ctx, docs, rev, docs_file, texts)
    if entries:
        save_acks(ctx, {**load_acks(ctx), **entries})
    return [(k, len(e["paths"])) for k, e in entries.items()]


def cmd_ack(ctx, a):
    docs = []
    for v in a.doc:
        d = doc_path(ctx, v)
        if not d.is_file():
            raise Fail(f"--doc {v}: {d} is not a file")
        docs.append(d)
    rows = write_acks(ctx, list(dict.fromkeys(docs)), a.sha or "HEAD", a.docs_file)
    for k, n in rows:
        print(f"ACK {k} {n}")
    print(f"ACKS: {len(rows)}")


def append_line(path, line):
    have = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    if line not in have:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(line + "\n")


def remove_line(path, line):
    if path.is_file():
        have = path.read_text(encoding="utf-8").splitlines()
        if line in have:
            path.write_text("".join(f"{x}\n" for x in have if x != line), encoding="utf-8")


def record_baseline(ctx, root, keys):
    """D/docs/stage.json: per staged or confirmed doc, the code state it was checked against (an ack entry at
    HEAD: its sha and the object ids of the paths it cites). status --task-dir judges the doc from there."""
    path = root / STAGE
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except ValueError:
        data = {}
    docs = data.get("docs") if isinstance(data.get("docs"), dict) else {}
    texts = {}
    for k in keys:
        copy = root / "new" / k
        texts[(ctx.home / k).resolve()] = (copy if copy.is_file() else ctx.home / k).read_text(
            encoding="utf-8", errors="replace") if (copy.is_file() or (ctx.home / k).is_file()) else ""
    docs.update(ack_entries(ctx, list(texts), "HEAD", texts=texts))
    path.write_text(json.dumps({"version": 1, "docs": docs}, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def cmd_stage(ctx, a):
    if not (a.doc or a.ack or a.delete):
        raise Fail("stage: pass --doc, --ack or --delete")
    root = stage_root(ctx, a)
    checked = []
    try:
        for v in a.doc or ():
            live = doc_path(ctx, v, True)
            k = ctx.key(live)
            new, base = root / "new" / k, root / "base" / k
            if not new.exists():
                new.parent.mkdir(parents=True, exist_ok=True)
                if live.is_file():
                    base.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(live, base)
                    shutil.copyfile(live, new)
                elif a.new:
                    new.write_bytes(b"")
                else:
                    raise Fail(f"{k} is not in the home {ctx.home}; pass --new to stage a new doc")
            remove_line(root / "deleted.txt", k)
            checked.append(k)
            print(f"STAGED {new}")
        for v in a.ack or ():
            k = ctx.key(doc_path(ctx, v, True))
            append_line(root / "acks.txt", k)
            checked.append(k)
            print(f"ACK-STAGED {k}")
        for v in a.delete or ():
            live = doc_path(ctx, v, True)
            k = ctx.key(live)
            (root / "new" / k).unlink(missing_ok=True)  # a deletion replaces an edit staged earlier
            if live.is_file() and not (root / "base" / k).is_file():  # apply checks the live doc did not move on
                (root / "base" / k).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(live, root / "base" / k)
            append_line(root / "deleted.txt", k)
            print(f"DELETE-STAGED {k}")
        if checked:
            record_baseline(ctx, root, list(dict.fromkeys(checked)))
    except OSError as e:
        raise Fail(f"cannot stage in {root}: {e}")


BLOCK_RE = re.compile(r"^FILE:[ \t]*(?P<file>[^\n]+?)[ \t]*\nANCHOR:[ \t]*(?P<anchor>[^\n]+?)[ \t]*\nREPLACE-WITH:[ \t]*\n(?P<text>.*?)\n?^WHY:[^\n]*$",
                      re.M | re.S)


def read_proposals(path):
    """(doc, [(anchor, text)], why not) of one doc check's file. No edits and no reason: no updates required."""
    try:
        text = Path(path).read_text(encoding="utf-8").replace("\r\n", "\n")
    except OSError as e:
        raise Fail(f"--apply {path}: {e}")
    m = re.search(r"^DOC:[ \t]*(.+?)[ \t]*$", text, re.M)
    if not m:
        raise Fail(f"--apply {path}: no DOC: line")
    doc, body = m.group(1).strip("`"), text[m.end():]
    blocks = list(BLOCK_RE.finditer(body))
    rest = BLOCK_RE.sub("", body).strip()
    if not blocks:
        return doc, [], None if re.match(r"DOCS: no updates required\b", rest) else "not in the proposal form"
    if re.search(r"^MORE:", rest, re.M):
        return doc, [], "more than 8 proposals"
    if rest.strip("`\n "):
        return doc, [], "text outside the proposal form"
    for b in blocks:
        if b["file"].strip("`") != doc:
            return doc, [], f"a block for {b['file']}"
        if re.match(r'"?append to\b', b["anchor"], re.I):
            return doc, [], f"anchor: {b['anchor']}"
        if re.search(r"^(FILE|ANCHOR|REPLACE-WITH):", b["text"], re.M):
            return doc, [], "a block with no WHY line"
    return doc, [(b["anchor"], b["text"]) for b in blocks], None


def edit_doc(raw, edits):
    """The doc's bytes with each anchor line replaced, or (None, why). Its newline style is kept."""
    text = raw.decode("utf-8")
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.replace("\r\n", "\n").split("\n")
    spots = {}
    for anchor, new in edits:
        hits = [i for i, x in enumerate(lines) if x.strip() == anchor.strip()]
        if len(hits) != 1:
            return None, f"anchor {'not found' if not hits else 'on ' + str(len(hits)) + ' lines'}: {anchor}"
        if hits[0] in spots:
            return None, f"two proposals for one line: {anchor}"
        spots[hits[0]] = new
    return nl.join(y for i, x in enumerate(lines) for y in ((spots[i].split("\n") if spots[i] else []) if i in spots else [x])).encode("utf-8"), None


def cmd_deliver(ctx, a):
    local = ctx.home_local
    if local and not a.task_dir:
        raise Fail("a LOCAL home needs --task-dir")
    if not local and git(ctx.repo, "status", "--porcelain", "--untracked-files=no") != "":
        raise Fail(f"{ctx.repo} is not a clean git tree")
    root = stage_root(ctx, a) if local else None
    todo, confirmed, back, seen, done, landed = [], [], [], set(), [], []
    for f in a.apply:  # every doc is read and judged before the first write
        doc, edits, why = read_proposals(f)
        p = doc_path(ctx, doc, local)
        if p in seen:
            raise Fail(f"two files for {doc}")
        seen.add(p)
        if re.search(r"^APPLIED: \S+\s*\Z", Path(f).read_text(encoding="utf-8"), re.M):
            done.append(doc)
            continue
        staged = root / "new" / ctx.key(p) if local else None
        source = staged if local and staged.exists() else p
        if not why and not source.is_file():
            why = "no such doc"
        if not why and not local and git(ctx.repo, "ls-files", "--error-unmatch", "--", str(p)) is None:
            why = "not a tracked file of this repo"  # a rollback could not bring it back
        if not why and edits and any(inside(p.as_posix(), x.as_posix()) for x in ctx.adrs):
            why = "an ADR"
        if not why and edits:
            try:
                new, why = edit_doc(source.read_bytes(), edits)
            except UnicodeDecodeError:
                why = "not UTF-8"
        if why:
            back.append((doc, why))
        elif edits:
            todo.append((doc, p, new, len(edits)))
            landed.append(f)
        else:
            confirmed.append((doc, p))
            landed.append(f)
    if todo or confirmed:
        paths = [str(p) if ctx.outside(p) else rel(ctx.repo, p) for _, p, *_ in todo] or [rel(ctx.repo, ctx.home / ".acks.json")]
        if not local:
            r = subprocess.run([*shlex.split(a.bars), "--paths", *paths], capture_output=True, text=True, encoding="utf-8")
            if not r.stdout.startswith("BARS: NONE"):
                raise Fail(f"not a doc-only change ({(r.stdout or r.stderr or 'no answer').strip().splitlines()[0]}): {' '.join(paths)}")
    head = ""
    stage = lambda **kw: cmd_stage(ctx, argparse.Namespace(**{**vars(a), "doc": None, "ack": None, "delete": None, "new": False, **kw}))
    with contextlib.redirect_stdout(io.StringIO()):  # stage prints its own lines
        if local:
            if todo:
                stage(doc=[str(p) for _, p, *_ in todo])
                for _, p, new, _ in todo:
                    (root / "new" / ctx.key(p)).write_bytes(new)
                stage(doc=[str(p) for _, p, *_ in todo])  # the baseline, read from the edited copy
            if confirmed:
                stage(ack=[str(p) for _, p in confirmed])
        elif todo or confirmed:
            start, acks = git(ctx.repo, "rev-parse", "HEAD").strip(), ctx.home / ".acks.json"
            old_acks = acks.read_bytes() if acks.is_file() else None

            def commit(message, *files):
                if git(ctx.repo, "add", "--", *files) is None:
                    raise Fail(f"git add {' '.join(files)} failed")
                if git(ctx.repo, "diff", "--cached", "--quiet") is None:
                    r = subprocess.run(["git", "-C", str(ctx.repo), "commit", "-q", "-m", message, *a.commit_arg], capture_output=True,
                                       text=True, stdin=subprocess.DEVNULL)
                    if r.returncode:
                        raise Fail(f"git commit failed: {(r.stderr or r.stdout).strip()[:300]}")
            try:
                if todo:
                    for _, p, new, _ in todo:
                        p.write_bytes(new)
                    commit(a.message, *[str(p) for _, p, *_ in todo])
                write_acks(ctx, [p for _, p, *_ in todo] + [p for _, p in confirmed], "HEAD")
                commit(a.ack_message, str(acks))
            except (Fail, OSError) as e:  # all or nothing: the tree was clean, so this drops only our own edits
                git(ctx.repo, "reset", "-q", "--hard", start)
                if old_acks is not None:
                    acks.write_bytes(old_acks)
                else:
                    acks.unlink(missing_ok=True)
                raise Fail(f"nothing delivered: {e}")
            head = "  HEAD: " + git(ctx.repo, "rev-parse", "HEAD").strip()
    for f in landed:
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(f"\nAPPLIED: {head.split()[-1] if head else 'staged'}\n")
    for doc in done:
        print(f"ALREADY {doc}")
    for doc, _, _, n in todo:
        print(f"DELIVERED {doc} {n}")
    for doc, _ in confirmed:
        print(f"CONFIRMED {doc}")
    for doc, why in back:
        print(f"FALLBACK {doc}: {why}")
    print(f"DELIVER: OK {len(todo)} CONFIRMED {len(confirmed)} FALLBACK {len(back)}{head}")


def diff_lines(a_text, b_text, a_name, b_name):
    return list(difflib.unified_diff(a_text.splitlines(), b_text.splitlines(), a_name, b_name, lineterm=""))


def cmd_staged(ctx, a):
    st, n = read_stage(ctx, a.task_dir, layer_of(ctx, a)), 0
    rd = lambda p: p.read_text(encoding="utf-8", errors="replace") if p and p.is_file() else ""
    for k, p in st["new"].items():
        state = stage_state(st, k)
        print(f"STAGED {k} {state}")
        n += 1
        if a.diff and state != "UNCHANGED":
            print("\n".join(diff_lines(rd(st["base"].get(k)), rd(p), f"a/{k}" if k in st["base"] else "/dev/null",
                                       f"b/{k}")))
    for k in st["deleted"]:
        print(f"DELETE {k}")
        n += 1
        if a.diff:
            print("\n".join(diff_lines(rd(ctx.home / k), "", f"a/{k}", "/dev/null")))
    for k in st["acks"]:
        print(f"ACK {k}")
        n += 1
    print(f"STAGED: {n}")


def renumber_adrs(ctx, st, texts, prior=None):
    """Staged new ADRs whose number the live folder already holds take the next free numbers: their file name,
    `# ADR-N` header and every ADR-N reference (and file name) on the lines the task added to its other staged docs
    are rewritten in texts (prior: {old key: new key} of an earlier apply, rewritten too). Returns {old key: new
    key} for this run."""
    renames = {}
    for folder in ctx.adrs:
        if not inside(folder.as_posix(), ctx.home.as_posix()):
            continue
        dated, live = adr_files(folder)
        if dated:
            continue
        taken = {n for n, _, _ in adr_numbered(live)}
        fk = ctx.key(folder)
        mine = []
        for k in texts:
            m = ADR_NUM_RE.match(posixpath.basename(k))
            if posixpath.dirname(k) == fk and k not in st["base"] and m and int(m.group(2)) \
                    and "template" not in k.lower():
                mine.append((int(m.group(2)), k, m))
        nxt = max(taken | {n for n, _, _ in mine} | {0}) + 1
        for n, k, m in sorted(mine):
            if n not in taken:
                continue
            label = str(nxt).zfill(adr_width(live))
            nxt += 1
            name = posixpath.basename(k)
            renames[k] = f"{fk}/{adr_name(False, live, label, name[m.end(3):] if m.group(3) else None)}"
    nums, names = {}, {}
    for old, new in {**(prior or {}), **renames}.items():
        mo, mn = ADR_NUM_RE.match(posixpath.basename(old)), ADR_NUM_RE.match(posixpath.basename(new))
        if mo and mn:
            nums[int(mo.group(2))], names[posixpath.basename(old)] = mn.group(2), posixpath.basename(new)
    if not nums:
        return renames
    ref = lambda text: ADR_REF_RE.sub(lambda m: f"ADR-{nums[int(m.group(1))]}" if int(m.group(1)) in nums
                                      else m.group(0), text)
    name_rx = re.compile("|".join(re.escape(x) for x in sorted(names, key=len, reverse=True)))
    fix = lambda line: name_rx.sub(lambda m: names[m.group(0)], ref(line))
    for k in list(texts):
        if k in renames:
            texts[k] = fix(texts[k])
            continue
        base = set(st["base"][k].read_text(encoding="utf-8", errors="replace").split("\n")) if k in st["base"] else set()
        texts[k] = "\n".join(l if l in base else fix(l) for l in texts[k].split("\n"))
    return renames


def merge_file(live, base_text, new_text):
    """(merged bytes, conflicts) of a 3-way merge of the task's change base -> new into the live doc."""
    with tempfile.TemporaryDirectory() as tmp:
        b, n = Path(tmp) / "base", Path(tmp) / "new"
        b.write_bytes(base_text.encode("utf-8"))
        n.write_bytes(new_text.encode("utf-8"))
        r = subprocess.run(["git", "merge-file", "-p", "-L", "live", "-L", "base", "-L", "task", str(live), str(b),
                            str(n)], capture_output=True)
    if r.returncode < 0 or r.returncode > 127:
        raise Fail(f"git merge-file failed on {live}: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout, r.returncode


APPLIED = ".applied.json"  # in a local home: {doc: the sha256 of what the last apply wrote there}


def read_applied(home):
    try:
        found = json.loads((home / APPLIED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        found = {}
    return found if isinstance(found, dict) else {}


def write_applied(home, wrote, docs, gone):
    new = {k: v for k, v in wrote.items() if k not in gone}
    new.update({k: hashlib.sha256((home / k).read_bytes()).hexdigest() for k in docs})
    if new != wrote:
        home.mkdir(parents=True, exist_ok=True)
        (home / APPLIED).write_text(json.dumps(new, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def by_person(live, key, base, wrote):
    """Whether the live doc holds a change no apply made: it is neither the copy the task started from nor what the last
    apply wrote. A doc that is gone is no such change."""
    if not live.is_file():
        return False
    data = live.read_bytes()
    return (base is None or data != base.read_bytes()) and hashlib.sha256(data).hexdigest() != wrote.get(key)


def cmd_apply(ctx, a):
    root = stage_root(ctx, a)
    record = root / "applied.json"
    try:
        done = json.loads(record.read_text(encoding="utf-8")) if record.is_file() else {}
    except ValueError:
        done = {}
    done = done if isinstance(done, dict) else {}
    if ctx.workspace and a.sha:
        raise Fail("apply --workspace acks each citation at the HEAD of its repo: drop --sha")
    full = "" if ctx.workspace else \
        (git(ctx.repo, "rev-parse", "--verify", "--quiet", f"{a.sha or 'HEAD'}^{{commit}}") or "").strip()
    if not full and not ctx.workspace:
        raise Fail(f"{a.sha or 'HEAD'} is not a commit in {ctx.repo}")
    st = read_stage(ctx, a.task_dir, layer_of(ctx, a))
    rd = lambda p: p.read_bytes().decode("utf-8", errors="replace")
    prev_ren, gone_done = done.get("renumbered") or {}, set(done.get("deleted") or [])
    acked_done = done.get("acks") if isinstance(done.get("acks"), dict) else {}
    cver = done.get("conflict_versions") if isinstance(done.get("conflict_versions"), dict) else {}
    version = lambda k: json.dumps(st["baseline"].get(k), sort_keys=True)  # a confirmation's version
    digest = lambda *ps: hashlib.sha256(b"\0".join(p.read_bytes() if p and p.is_file() else b"" for p in ps)).hexdigest()
    copy_ver = lambda k: digest(st["new"][k], st["base"].get(k), ctx.home / renames_all.get(k, k))  # copy and live doc
    del_ver = lambda k: "delete:" + digest(ctx.home / k)  # a deletion's: the live doc it met
    renames_all = dict(prev_ren)
    resolved = []
    for v in a.resolved or ():  # merged by hand: never retried, acked at S
        k = ctx.key(doc_path(ctx, v, True))
        if k not in st["new"] and k not in st["deleted"]:
            raise Fail(f"--resolved {v}: {k} is not staged in {root}")
        resolved.append(k)
        print(f"RESOLVED {k}")
    if resolved and not a.dry_run:
        try:
            for k in resolved:
                cver.pop(k, None)
                if k in st["new"]:
                    (root / "base" / k).parent.mkdir(parents=True, exist_ok=True)
                    (root / "base" / k).write_bytes(st["new"][k].read_bytes())
                    st["base"][k] = root / "base" / k
                else:
                    gone_done.add(k)
        except OSError as e:
            raise Fail(f"cannot record {root}: {e}")
        write_acks(ctx, [(ctx.home / k).resolve() for k in resolved if k.lower().endswith(".md")
                         and (ctx.home / k).is_file() and not is_adr(ctx, (ctx.home / k).resolve())], full or "HEAD")
    # an applied copy becomes its own base: only a copy staged or changed since then is applied again
    texts = {k: rd(p) for k, p in st["new"].items() if stage_state(st, k) != "UNCHANGED" and k not in resolved}
    skipped = sorted(k for k in texts if k not in st["base"] and not texts[k].strip())
    for k in skipped:
        del texts[k]
    deleted = [k for k in st["deleted"] if k not in texts and k not in gone_done and k not in resolved]
    wrote = read_applied(ctx.home)
    changed = [k for k in [*texts, *deleted] if by_person(ctx.home / renames_all.get(k, k), renames_all.get(k, k),
                                                          st["base"].get(k), wrote)] if a.keep_changed else []
    texts = {k: t for k, t in texts.items() if k not in changed}
    deleted = [k for k in deleted if k not in changed]
    for k in changed:
        print(f"SKIPPED {k} changed in your checkout {st['new'].get(k) or root / 'deleted.txt'}")
    known = {}  # a conflict reported before whose copy (or live doc, for a deletion) did not change since
    for k in list(texts) + deleted:
        c = cver.get(k)
        if isinstance(c, dict) and c.get("version") == (copy_ver(k) if k in texts else del_ver(k)):
            known[k] = c
            texts.pop(k, None)
    deleted = [k for k in deleted if k not in known]
    acks_due = [k for k in st["acks"] if acked_done.get(k) != version(k)]
    for k, c in known.items():
        print(f"CONFLICT-KNOWN {c.get('doc', k)} {c.get('path', '')}".rstrip())
    if done and not (texts or deleted or acks_due or resolved) and sorted(changed) == (done.get("skipped") or []):
        print(f"APPLY: ALREADY {done.get('date', '?')}")
        return
    for k in skipped:
        print(f"SKIPPED {k} empty")
    renames = renumber_adrs(ctx, st, texts, prev_ren)
    renames_all.update(renames)
    for old, new in renames.items():
        print(f"RENUMBERED {old} -> {new}")
    applied, conflicts, writes, landed = [], [], [], []
    for k in sorted(texts, key=lambda k: renames.get(k, k)):
        final = renames.get(k, k)
        live = ctx.home / final
        if k in st["base"] and not live.is_file():
            print(f"CONFLICT {final} live doc gone")
            conflicts.append(final)
            cver[k] = {"version": copy_ver(k), "doc": final, "path": "live doc gone"}
            writes.append((root / "conflict" / final, texts[k].encode("utf-8")))
            continue
        if not live.is_file():
            data, bad = texts[k].encode("utf-8"), 0
        else:
            data, bad = merge_file(live, rd(st["base"][k]) if k in st["base"] else "", texts[k])
        if bad:
            out = root / "conflict" / final
            print(f"CONFLICT {final} {out}")
            conflicts.append(final)
            cver[k] = {"version": copy_ver(k), "doc": final, "path": str(out)}
            writes.append((out, data))
            continue
        print(f"APPLIED {final}")
        applied.append(final)
        landed.append((k, final))
        writes.append((live, data))
    gone = []
    for k in deleted:
        live, base = ctx.home / k, st["base"].get(k)
        if live.is_file() and base and live.read_bytes() != base.read_bytes():
            print(f"CONFLICT {k} live doc changed")
            conflicts.append(k)
            cver[k] = {"version": del_ver(k), "doc": k, "path": "live doc changed"}
            continue
        print(f"DELETED {k}")
        gone.append(k)
    lines = []
    if not a.dry_run:
        try:
            for path, data in writes:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            for k in gone:
                (ctx.home / k).unlink(missing_ok=True)
            for k, final in landed:  # the applied version is the base of any later edit
                for sub in ("new", "base"):
                    (root / sub / final).parent.mkdir(parents=True, exist_ok=True)
                    (root / sub / final).write_bytes(texts[k].encode("utf-8"))
                    if final != k:
                        (root / sub / k).unlink(missing_ok=True)
            write_applied(ctx.home, wrote, [f for _, f in landed], gone)
        except OSError as e:
            raise Fail(f"cannot apply: {e}")
        got = {f for f in ctx.adrs for k in applied + gone
               if (ctx.home / k).parent.resolve() == f and (ctx.home / k).name.lower() not in ("index.md", "readme.md")}
        lines = [adr_index(f) for f in ctx.adrs if f in got]
    for line in lines:
        print(line)
    acked = [k for k in dict.fromkeys(applied + [x for x in acks_due if x not in conflicts])
             if k.lower().endswith(".md") and (a.dry_run or (ctx.home / k).is_file())
             and not is_adr(ctx, (ctx.home / k).resolve())]
    if not a.dry_run:
        write_acks(ctx, [(ctx.home / k).resolve() for k in acked], full or "HEAD")
    for k in acked:
        print(f"ACKED {k}")
    print(f"APPLY: OK {len(applied) + len(gone)} CONFLICT {len(conflicts)}")
    if not a.dry_run:
        try:
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text(json.dumps({
                "sha": full[:12], "date": datetime.date.today().isoformat(),
                "applied": list(dict.fromkeys((done.get("applied") or []) + applied + gone)),
                "conflicts": conflicts + [c.get("doc", k) for k, c in known.items()],
                "conflict_versions": {k: c for k, c in cver.items() if k not in [x for x, _ in landed] + gone},
                "renumbered": {**prev_ren, **renames},
                "deleted": sorted(gone_done | set(gone)),
                "resolved": sorted(set(done.get("resolved") or []) | set(resolved)),
                **({"skipped": sorted(changed)} if changed else {}),
                "acks": {**acked_done, **{k: version(k) for k in acks_due if k not in conflicts}}},
                indent=2) + "\n", encoding="utf-8")
        except OSError as e:
            raise Fail(f"cannot write {record}: {e}")


# ---------- move and adr merge ----------

def ls_files(ctx, *args):
    out = git(ctx.repo, "ls-files", "-z", *args)
    if out is None:
        raise Fail(f"{ctx.repo} is not a git repo")
    return [f for f in out.split("\0") if f]


def relink(raw, f_old, f_new, mover):
    """The new link target when the file holding it moves from f_old to f_new and its target moves by
    `mover`, or None when it still resolves. Keeps the anchor or query, a leading /, %-encoding."""
    if is_external(raw):
        return None
    cut = min([i for i in (raw.find("#"), raw.find("?")) if i >= 0], default=len(raw))
    path, suffix = raw[:cut], raw[cut:]
    dec = unquote(path).replace("\\", "/")
    if not dec:
        return None
    root = dec.startswith("/")
    old = posixpath.normpath(dec.lstrip("/") if root else posixpath.join(posixpath.dirname(f_old), dec))
    if old == "." or old.startswith("../") or old == "..":
        return None
    new = mover(old) or old
    if root:
        if new == old:
            return None
        out = "/" + new
    else:
        d_new = posixpath.dirname(f_new)
        if posixpath.normpath(posixpath.join(d_new, dec)) == new:
            return None
        out = posixpath.relpath(new, d_new or ".")
    if dec.endswith("/"):
        out += "/"
    if "%" in path or " " in out:
        out = quote(out, safe="/()[]+@!$&',;=:~*")
    return out + suffix


def recite(code, mover):
    """A backticked repo-relative citation of a moved path, rewritten; else None."""
    if "\\" in code:
        return None
    p = clean_path(code)
    new = mover(p) if p else None
    i = code.find(p) if new else -1
    return code[:i] + new + code[i + len(p):] if i >= 0 else None


def rewrite_line(line, dest_fn, tick_fn, text_fn=None):
    """(new line, rewritten links and citations): dest_fn per link target, tick_fn per inline code, text_fn
    on the rest. Each returns the new text or None to keep it."""
    spans = [(s, e, dest_fn, t) for s, e, t in link_spans(line)]
    spans += [(m.start(1), m.end(1), tick_fn, m.group(1)) for m in TICK_RE.finditer(line)]
    out, pos, n = [], 0, 0
    keep = lambda seg: (text_fn(seg) if text_fn else seg)
    for s, e, fn, t in sorted(spans, key=lambda x: x[0]):
        if s < pos:
            continue
        out.append(keep(line[pos:s]))
        new = fn(t)
        n += new is not None and new != t
        out.append(t if new is None else new)
        pos = e
    out.append(keep(line[pos:]))
    return "".join(out), n


def needles(olds):
    """A regex matching any text that may refer to one of the moved paths: each basename, raw or %-encoded."""
    names = {posixpath.basename(o) for o in olds}
    names |= {quote(n) for n in names}
    return re.compile("|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)))


def plan_edits(ctx, moved_files, mover, olds, per_file=None):
    """Rewrite in memory every tracked Markdown file and each moved one: links to moved paths, links inside
    moved files, backticked citations. olds: the moved paths (a file naming none of their basenames is
    skipped). per_file: {old path: (text_fn, post_fn)} for extra edits.
    Returns ({old path: (text, newline)} for changed files, [(new path, line)] per rewritten link)."""
    moved = set(moved_files)
    mds = {f for f in ls_files(ctx) if f.lower().endswith(MD_EXT)}
    mds |= {f for f in moved if f.lower().endswith(MD_EXT)}
    hint = needles(olds)
    edits, relinked = {}, []
    for f in sorted(mds):
        path = ctx.repo / f
        if not path.is_file():
            continue
        text, nl = read_nl(path)
        if f not in moved and not hint.search(text):
            continue
        f_new = mover(f) or f
        text_fn, post_fn = (per_file or {}).get(f, (None, None))
        lines = text.split("\n")
        for n, _ in prose_lines(text):
            new, k = rewrite_line(lines[n - 1], lambda raw: relink(raw, f, f_new, mover),
                                  lambda code: recite(code, mover), text_fn)
            lines[n - 1] = new
            relinked += [(f_new, n)] * k
        new_text = "\n".join(lines)
        if post_fn:
            new_text = post_fn(new_text)
        if new_text != text:
            edits[f] = (new_text, nl)
    return edits, relinked


def read_text(ctx, f):
    """A tracked text file's text with \\n newlines (None for a binary, missing or huge one)."""
    if f.lower().endswith(BINARY_EXT):
        return None
    try:
        data = (ctx.repo / f).read_bytes()
    except OSError:
        return None
    if len(data) > TEXT_MAX or b"\0" in data[:8000]:
        return None
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n")


def scan_refs(ctx, olds, folder, mover, adr_olds=None, skip=(), target=None, md=False, leave=()):
    """One read of each tracked text file. (file, line, old) per mention of a moved path in a non-Markdown file
    (md: in a Markdown file too; leave: files not read) (a one-segment folder counts only followed by a slash);
    with adr_olds {number: label}, then (file, line, ADR-<label>) per mention of a merged ADR's number outside the
    skip files (a target ADR's header and a Formerly: line left out)."""
    alts = [f"(?P<p{i}>{re.escape(o)})" + ("/" if folder and "/" not in o else r"(?![\w-]|\.\w)")
            for i, o in enumerate(olds)]
    pat = re.compile(r"(?:(?<=\./)|(?<![\w./-]))(?:" + "|".join(alts) + ")")
    hint = needles(olds)
    paths, adrs = [], []
    for f in ls_files(ctx):
        if f in leave:
            continue
        want_path = md or not f.lower().endswith(MD_EXT)
        want_adr = bool(adr_olds) and f not in skip
        text = read_text(ctx, f) if want_path or want_adr else None
        if text is None:
            continue
        want_path = want_path and hint.search(text)
        want_adr = want_adr and "ADR" in text
        if not (want_path or want_adr):
            continue
        in_target = posixpath.dirname(f) == target
        for n, line in enumerate(text.split("\n"), 1):
            if want_path:
                for i in sorted({int(m.lastgroup[1:]) for m in pat.finditer(line)}):
                    paths.append((mover(f) or f, n, olds[i]))
            if want_adr and not (line.startswith("Formerly: ") or (in_target and line.startswith("# "))):
                for num in dict.fromkeys(int(m.group(1)) for m in ADR_REF_RE.finditer(line)):
                    if num in adr_olds:
                        adrs.append((f, n, f"ADR-{adr_olds[num]}"))
    return paths + adrs


def touched_file(ctx):
    """<git dir>/tempo-docs-touched: the files earlier moves and merges renamed or edited, one per line from the
    git root; None outside git."""
    g = git(ctx.repo, "rev-parse", "--absolute-git-dir")
    return Path(g.strip()) / TOUCHED if g and g.strip() else None


def touched(ctx):
    t = touched_file(ctx)
    try:
        return set(t.read_text(encoding="utf-8").splitlines()) if t else set()
    except OSError:
        return set()


def dirty(ctx, paths):
    """Tracked files among paths with uncommitted changes (staged or not) that no earlier move or merge made."""
    out = (git(ctx.repo, "status", "--porcelain", "-z", "--", *paths) or "").split("\0")
    ours, bad, i = touched(ctx), [], 0
    while i < len(out):
        e = out[i]
        i += 1
        if len(e) < 4 or e[:2] == "??":
            continue
        if e[0] in "RC":
            i += 1  # the rename's source path
        p = e[3:]  # porcelain paths are from the git root
        if p not in ours:
            bad.append(p[len(ctx.prefix):] if p.startswith(ctx.prefix) else p)
    return bad


def apply_moves(ctx, moves, edits, mover):
    tracked = set(ls_files(ctx))
    try:
        for old, new in moves:
            (ctx.repo / new).parent.mkdir(parents=True, exist_ok=True)
            if old in tracked:
                if git(ctx.repo, "mv", "--", old, new) is None:
                    raise Fail(f"git mv {old} {new} failed")
            else:
                os.replace(ctx.repo / old, ctx.repo / new)
        for old, (text, nl) in edits.items():
            write_nl(ctx.repo / (mover(old) or old), text, nl)
        t = touched_file(ctx)
        if t:
            done = dict.fromkeys([n for _, n in moves] + [mover(o) or o for o in edits])
            with open(t, "a", encoding="utf-8") as fh:
                fh.write("".join(f"{ctx.prefix}{p}\n" for p in done))
    except OSError as e:
        raise Fail(f"cannot move: {e}")


def prune(folder):
    """Remove the empty folders left under `folder`, the folder itself included."""
    if not folder.is_dir():
        return
    for d, _, _ in sorted(os.walk(folder), key=lambda t: -len(t[0])):
        try:
            os.rmdir(d)
        except OSError:
            pass


def move_local(ctx, a):
    """move --local: copy tracked docs into a local folder, untrack and remove the source, relink inside the moved
    docs only (a tracked file never points into an untracked folder: it is reported as REF), then ack them."""
    src, dst = ctx.inner("--from", a.src), ctx.inner("--to", a.to, True)
    s = rel(ctx.repo, src)
    if not src.exists():
        raise Fail(f"--from {a.src} does not exist")
    if s == ".":
        raise Fail("--from must not be the repo root")
    if ctx.local(src):
        raise Fail(f"--from {a.src} is a local folder already")
    if not ctx.local(dst):
        raise Fail(f"--to {a.to} is not a local folder (under .tempo/ or gitignored); drop --local to git mv")
    if dst.is_file() or (dst.is_dir() and any(p.is_file() for p in dst.rglob("*"))):
        raise Fail(f"--to {a.to} exists")
    if inside(dst.as_posix(), src.as_posix()):
        raise Fail(f"--to {a.to} is inside --from {s}")
    tracked = ls_files(ctx, "--", s)
    files = sorted(set(tracked) | set(ls_files(ctx, "-o", "--exclude-standard", "--", s)))
    if not files:
        raise Fail(f"--from {s} holds no file to move")
    bad = dirty(ctx, files)
    if bad:
        raise Fail(f"uncommitted changes in {', '.join(bad)}; commit or stash them first")
    d = Path(os.path.relpath(dst, ctx.repo)).as_posix()
    mover = lambda p: d + p[len(s):] if inside(p, s) else None
    moves = [(f, mover(f)) for f in files]
    edits, relinked = {}, []
    for f, f_new in moves:
        if not f.lower().endswith(MD_EXT):
            continue
        text, nl = read_nl(ctx.repo / f)
        lines = text.split("\n")
        for n, _ in prose_lines(text):
            lines[n - 1], k = rewrite_line(lines[n - 1], lambda raw: relink(raw, f, f_new, mover),
                                           lambda code: recite(code, mover))
            relinked += [(f_new, n)] * k
        if "\n".join(lines) != text:
            edits[f] = ("\n".join(lines), nl)
    refs = scan_refs(ctx, [s], src.is_dir(), mover, md=True, leave=set(files))
    exclude = None
    if not ctx.outside(dst) and git(ctx.repo, "check-ignore", "-q", "--", str(dst)) is None:
        exclude = f"/{ctx.prefix}{rel(ctx.repo, dst)}/"
    for old, new in moves:
        print(f"MOVED {old} -> {new}")
    for f, n in relinked:
        print(f"RELINKED {f}:{n}")
    for f, n, old in refs:
        print(f"REF {f}:{n} {old}")
    if exclude:
        print(f"EXCLUDED {exclude}")
    if not a.dry_run:
        try:
            for old, new in moves:
                target = Path(os.path.normpath(ctx.repo / new))
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ctx.repo / old, target)
                if old in edits:
                    write_nl(target, *edits[old])
            if exclude:
                ex = Path((git(ctx.repo, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude")
                           or "").strip())
                ex.parent.mkdir(parents=True, exist_ok=True)
                have = ex.read_text(encoding="utf-8") if ex.is_file() else ""
                if exclude not in [l.strip() for l in have.splitlines()]:
                    ex.write_text(have + ("" if not have or have.endswith("\n") else "\n") + exclude + "\n",
                                  encoding="utf-8")
        except OSError as e:
            raise Fail(f"cannot move: {e}")
        if tracked and git(ctx.repo, "--literal-pathspecs", "rm", "-r", "-q", "--cached", "--", *tracked) is None:
            raise Fail(f"git rm --cached {s} failed")
        for old, _ in moves:
            (ctx.repo / old).unlink(missing_ok=True)
        if src.is_dir():
            prune(src)
        ctx.home, ctx.adrs = dst, [dst / "adr"]
        write_acks(ctx, [Path(os.path.normpath(ctx.repo / n)) for _, n in moves if n.lower().endswith(".md")
                         and not is_adr(ctx, Path(os.path.normpath(ctx.repo / n)))], "HEAD")
    print(f"MOVE: OK {len(moves)} {len(relinked)} REFS {len(refs)}")


def cmd_move(ctx, a):
    if a.local:
        return move_local(ctx, a)
    src, dst = ctx.inner("--from", a.src), ctx.inner("--to", a.to)
    dst_local = ctx.local(dst) and not tracked_target(ctx, dst)
    if ctx.local(src) or dst_local:
        msg = (f"{'--from ' + a.src if ctx.local(src) else '--to ' + a.to} is a local folder (git does not "
               "track it): git mv cannot move into or out of it. move --local moves tracked docs into one")
        if not ctx.local(src) and ".tempo" in Path(rel(ctx.repo, dst)).parts:
            msg += (". To keep it tracked instead, add these lines to .gitignore (this command never edits it): "
                    "!.tempo/, .tempo/*, !.tempo/config.yaml, !.tempo/docs/")
        raise Fail(msg)
    s, d = rel(ctx.repo, src), rel(ctx.repo, dst)
    if not src.exists():
        raise Fail(f"--from {a.src} does not exist")
    if s == "." or d == ".":
        raise Fail("--from and --to must not be the repo root")
    if dst.exists() or os.path.lexists(dst):
        raise Fail(f"--to {d} exists")
    if inside(d, s):
        raise Fail(f"--to {d} is inside --from {s}")
    if src.is_file():
        files = [s]
    else:
        files = sorted(set(ls_files(ctx, "--", s)) | set(ls_files(ctx, "-o", "--exclude-standard", "--", s)))
    if not files:
        raise Fail(f"--from {s} holds no file to move")
    bad = dirty(ctx, files)
    if bad:
        raise Fail(f"uncommitted changes in {', '.join(bad)}; commit or stash them first")
    mover = lambda p: d + p[len(s):] if inside(p, s) else None
    moves = [(f, mover(f)) for f in files]
    edits, relinked = plan_edits(ctx, files, mover, [s])
    refs = scan_refs(ctx, [s], src.is_dir(), mover)
    for old, new in moves:
        print(f"MOVED {old} -> {new}")
    for f, n in relinked:
        print(f"RELINKED {f}:{n}")
    for f, n, old in refs:
        print(f"REF {f}:{n} {old}")
    if not a.dry_run:
        apply_moves(ctx, moves, edits, mover)
        if src.is_dir():
            prune(src)
    print(f"MOVE: OK {len(moves)} {len(relinked)} REFS {len(refs)}")


def cmd_adr_merge(ctx, a):
    one_adr(a)
    src = ctx.inner("--from", a.src)
    s, target = rel(ctx.repo, src), rel(ctx.repo, ctx.adr)
    if ctx.local(src) or ctx.local(ctx.adr):
        raise Fail(f"{'--from ' + a.src if ctx.local(src) else 'the ADR folder ' + str(ctx.adr)} is a local folder "
                   "(git does not track it): adr merge moves ADRs with git mv between tracked folders")
    if not src.is_dir():
        raise Fail(f"--from {a.src} is not a folder")
    if src == ctx.adr:
        raise Fail(f"--from {s} is the target ADR folder")
    _, files = adr_files(src)
    if not files:
        raise Fail(f"--from {s} holds no ADR file")
    dated, existing = adr_files(ctx.adr)
    label, today = adr_next(dated, existing), datetime.date.today().isoformat()
    moves, rows, renum, own = [], [], {}, {}
    for n, old_label, p in files:
        if ADR_DATE_RE.match(p.name):
            rest, new_label = p.name[11:], old_label if dated else label
        else:
            m = ADR_NUM_RE.match(p.name)
            rest = p.name[m.end(3):] if m.group(3) else (slug(adr_meta(p)[0]) + ".md" if dated else None)
            new_label = today if dated else label
            renum.setdefault(n, new_label)
        if not dated:
            label = str(int(label) + 1).zfill(len(label))
        old, new = rel(ctx.repo, p), f"{target}/{adr_name(dated, existing, new_label, rest)}"
        if (ctx.repo / new).exists() or new in own.values():
            raise Fail(f"{new} exists")
        moves.append((old, new))
        rows.append((old, new, old_label, new_label))
        own[old] = new
    bad = dirty(ctx, [o for o, _ in moves])
    if bad:
        raise Fail(f"uncommitted changes in {', '.join(bad)}; commit or stash them first")
    mover = own.get
    sib = (lambda seg: ADR_REF_RE.sub(
        lambda m: f"ADR-{renum[int(m.group(1))]}" if int(m.group(1)) in renum else m.group(0), seg)
           ) if renum and not dated else None

    def post(old_label, new_label):
        def fn(text):
            lines = text.split("\n")
            h = next((i for i, l in enumerate(lines) if l.startswith("# ")), None)
            if h is not None and not dated:
                lines[h] = ADR_REF_RE.sub(f"ADR-{new_label}", lines[h], count=1)
            lines.insert(0 if h is None else h + 1, f"Formerly: ADR-{old_label} in {s}")
            return "\n".join(lines)
        return fn

    per_file = {old: (sib, post(ol, nl)) for old, _, ol, nl in rows}
    edits, relinked = plan_edits(ctx, list(own), mover, list(own), per_file)
    refs = scan_refs(ctx, list(own), False, mover, {n: lab for n, lab, _ in adr_numbered(files)}, own, target)
    for old, new, ol, nl in rows:
        print(f"MERGED {old} -> {new} ADR-{ol} -> ADR-{nl}")
    if (src / "index.md").is_file():
        print(f"LEFT {s}/index.md")
    for f, n in relinked:
        print(f"RELINKED {f}:{n}")
    for f, n, old in refs:
        print(f"REF {f}:{n} {old}")
    if not a.dry_run:
        ctx.adr.mkdir(parents=True, exist_ok=True)
        apply_moves(ctx, moves, edits, mover)
        prune(src)
    print(f"ADR-MERGE: OK {len(moves)} REFS {len(refs)}")


def cmd_adr_settle(ctx, a):
    """The ADR numbers and indexes after an integrate: what this task added gives way to what the base holds."""
    lines = lambda *x: (git(ctx.repo, *x) or "").splitlines()
    if git(ctx.repo, "rev-parse", "--verify", f"{a.base}^{{commit}}") is None:
        raise Fail(f"--base {a.base}: no such commit")
    if lines("status", "--porcelain", "--untracked-files=no"):
        raise Fail(f"{ctx.repo} is not a clean git tree")
    changed = [f for f in lines("diff", "--name-only", "--no-renames", "--diff-filter=d", a.base, "HEAD")]
    order_of = {c: i for i, c in enumerate(lines("rev-list", "--reverse", f"{a.base}..HEAD"))}

    def added_in(path):
        found = [c for c in lines("log", "--diff-filter=A", "--no-renames", "--format=%H", f"{a.base}..HEAD", "--", path) if c in order_of]
        return min(found, key=order_of.get, default=None)

    def files_of(commit):
        """The files the order that holds this commit changed: its branch, less the orders merged before it."""
        for i, branch in enumerate(a.order):
            if git(ctx.repo, "merge-base", "--is-ancestor", commit, branch) is not None:
                return set(lines("log", "--format=", "--name-only", "--no-renames", f"{a.base}..{branch}", *[f"^{b}" for b in a.order[:i]]))
        return set(lines("show", "--format=", "--name-only", "--no-renames", commit))

    moves, refs, report, paths, renumbered = {}, [], [], set(), 0
    folders = [f for f in ctx.adrs if f.is_dir() and not ctx.local(f)]
    for folder in folders:
        dated, files = adr_files(folder)
        numbered = [(n, label, p) for n, label, p in adr_numbered(files) if git(ctx.repo, "ls-files", "--error-unmatch", "--", rel(ctx.repo, p)) is not None]
        if dated:
            continue
        nxt = max((n for n, _, _ in numbered), default=0) + 1
        for n in sorted({n for n, _, _ in numbered}):
            same = [(label, p) for m, label, p in numbered if m == n]
            if len(same) < 2:
                continue
            mine = [(label, p) for label, p in same if git(ctx.repo, "cat-file", "-e", f"{a.base}:{rel(ctx.repo, p)}") is None]
            mine.sort(key=lambda x: order_of.get(added_in(rel(ctx.repo, x[1])), 0))
            took = len(mine) < len(same)
            for label, p in mine if took else mine[1:]:
                m, new = ADR_NUM_RE.match(p.name), str(nxt).zfill(adr_width(files))
                nxt += 1
                old, to = rel(ctx.repo, p), rel(ctx.repo, folder / adr_name(False, files, new, p.name[m.end(3):] if m.group(3) else None))
                moves[old] = (to, n, new, None if took else files_of(added_in(old)))
                report.append(f"RENUMBERED {old} -> {to}: " + (f"the base took {label}" if took else "both new in this task, kept the one added first"))
    def own_line(f, n):
        """The kept ADR's own file, or the index: its number there is not in doubt."""
        m = ADR_NUM_RE.match(posixpath.basename(f))
        return posixpath.basename(f) == "index.md" or bool(m and int(m.group(2)) == n)

    for f in changed if moves else []:
        path = ctx.repo / f
        if not path.is_file() or path.is_symlink() or b"\0" in path.read_bytes()[:8000]:
            continue
        text, nl = read_nl(path)
        before = set((git(ctx.repo, "show", f"{a.base}:{f}") or "").replace("\r\n", "\n").split("\n"))
        out = text.split("\n")
        for i, line in enumerate(out):
            if line in before:
                continue
            for old, (to, n, new, scope) in moves.items():
                line = line.replace(posixpath.basename(old), posixpath.basename(to))
                hits = [m for m in ADR_REF_RE.finditer(line) if int(m.group(1)) == n]
                if hits and (f == old if f in moves else scope is None or f in scope):
                    line = ADR_REF_RE.sub(lambda m: f"ADR-{new}" if int(m.group(1)) == n else m.group(0), line)
                elif hits and scope is not None and not (posixpath.dirname(f) == posixpath.dirname(old) and own_line(f, n)):
                    refs.append(f"ADR-REF {f}:{i + 1} {hits[0].group(0)}")
            out[i] = line
        if (new_text := "\n".join(out)) != text:
            write_nl(path, new_text, nl)
            paths.add(moves[f][0] if f in moves else f)
    for old, (to, *_) in moves.items():
        if git(ctx.repo, "mv", "--", old, to) is None:
            raise Fail(f"git mv {old} {to} failed")
        paths |= {old, to}
        renumbered += 1
    for folder in folders:
        at = rel(ctx.repo, folder)
        if any(inside(f, at) for f in changed) and adr_index(folder, check=True).endswith(" OUTDATED"):
            adr_index(folder)
            paths.add(f"{at}/index.md")
            report.append(f"INDEX {at}/index.md")
    sha = None
    if paths:
        for p in sorted(paths):
            git(ctx.repo, "add", "-A", "--", p)
        r = subprocess.run(["git", "-C", str(ctx.repo), "commit", "-q", "-m", a.commit_message, *a.commit_arg, "--", *sorted(paths)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode:
            raise Fail(f"git commit: {(r.stderr.strip() or r.stdout.strip() or 'failed').splitlines()[-1]}")
        sha = lines("rev-parse", "HEAD")[0]
    print("\n".join([*report, *dict.fromkeys(refs), f"ADR-SETTLE: {renumbered} COMMIT {sha or 'NIL'}"]))


# ---------- main ----------

def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo")
    common.add_argument("--home")
    common.add_argument("--adr", action="append")
    ap = argparse.ArgumentParser(prog="tempo_docs.py", description="TEMPO project docs helper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status", parents=[common])
    s.add_argument("--format", choices=("text", "json"), default="text")
    s.add_argument("--docs-file")
    s.add_argument("--since", action="append")
    s.add_argument("--task-dir")
    s.add_argument("--layer", choices=tuple(LAYERS))
    s.add_argument("--scope")
    s.add_argument("--workspace")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("links", parents=[common])
    s.add_argument("--docs-file")
    s.add_argument("--scope")
    s.set_defaults(fn=cmd_links)
    s = sub.add_parser("stamp", parents=[common])
    s.add_argument("--sha")
    s.add_argument("--docs-file")
    s.add_argument("--workspace")
    s.set_defaults(fn=cmd_stamp)
    s = sub.add_parser("ack", parents=[common])
    s.add_argument("--doc", action="append", required=True)
    s.add_argument("--sha")
    s.add_argument("--docs-file")
    s.add_argument("--workspace")
    s.add_argument("--worktree", action="append")
    s.set_defaults(fn=cmd_ack)
    s = sub.add_parser("stage", parents=[common])
    s.add_argument("--task-dir", required=True)
    s.add_argument("--doc", action="append")
    s.add_argument("--new", action="store_true")
    s.add_argument("--ack", action="append")
    s.add_argument("--delete", action="append")
    s.add_argument("--workspace")
    s.add_argument("--worktree", action="append")
    s.add_argument("--layer", choices=tuple(LAYERS))
    s.set_defaults(fn=cmd_stage)
    s = sub.add_parser("deliver", parents=[common])
    s.add_argument("--apply", action="append", required=True)
    s.add_argument("--bars", required=True)
    s.add_argument("--message", required=True)
    s.add_argument("--ack-message", default="docs: confirm docs current")
    s.add_argument("--commit-arg", action="append", default=[])
    s.add_argument("--task-dir")
    s.add_argument("--workspace")
    s.add_argument("--worktree", action="append")
    s.add_argument("--layer", choices=tuple(LAYERS))
    s.set_defaults(fn=cmd_deliver)
    s = sub.add_parser("staged", parents=[common])
    s.add_argument("--task-dir", required=True)
    s.add_argument("--diff", action="store_true")
    s.add_argument("--layer", choices=tuple(LAYERS))
    s.set_defaults(fn=cmd_staged)
    s = sub.add_parser("apply", parents=[common])
    s.add_argument("--task-dir", required=True)
    s.add_argument("--sha")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--workspace")
    s.add_argument("--layer", choices=tuple(LAYERS))
    s.add_argument("--resolved", action="append")
    s.add_argument("--keep-changed", action="store_true")
    s.set_defaults(fn=cmd_apply)
    s = sub.add_parser("move", parents=[common])
    s.add_argument("--from", dest="src", required=True)
    s.add_argument("--to", required=True)
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--local", action="store_true")
    s.set_defaults(fn=cmd_move)
    adr = sub.add_parser("adr").add_subparsers(dest="adr_cmd", required=True)
    s = adr.add_parser("next", parents=[common])
    s.add_argument("--title", action="append", required=True)
    s.add_argument("--task-dir")
    s.add_argument("--layer", choices=tuple(LAYERS))
    s.set_defaults(fn=cmd_adr_next)
    s = adr.add_parser("list", parents=[common])
    s.set_defaults(fn=cmd_adr_list)
    s = adr.add_parser("index", parents=[common])
    s.add_argument("--check", action="store_true")
    s.add_argument("--adopt", action="store_true")
    s.set_defaults(fn=cmd_adr_index)
    s = adr.add_parser("merge", parents=[common])
    s.add_argument("--from", dest="src", required=True)
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_adr_merge)
    s = adr.add_parser("settle", parents=[common])
    s.add_argument("--base", required=True)
    s.add_argument("--order", action="append", default=[])
    s.add_argument("--commit-message", default="docs: renumber ADR / refresh ADR index")
    s.add_argument("--commit-arg", action="append", default=[])
    s.set_defaults(fn=cmd_adr_settle)
    a = ap.parse_args(argv)
    try:
        a.fn(Ctx(a), a)
    except Fail as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
