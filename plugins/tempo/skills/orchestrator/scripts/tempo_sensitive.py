#!/usr/bin/env python3
"""TEMPO sensitive: does a change touch code that can do harm? The one place that says when a diff needs a security review.

  tempo_sensitive.py --repo R --base SHA --head REF [--paths P ...]

It reads the lines `git diff <base> <head>` adds and removes, in production files only: tests, docs, translations,
style sheets and lockfiles never count, and neither does a line that is only a comment. Per hit it prints
  SENSITIVE: <CODE> <path>:<line> | <what>      at most 3 per code and file, then `... and <n> more`; the line of a
                                                removed line is the old file's
and last `SENSITIVE: YES (<codes>)` or `SENSITIVE: NO`. <what> is the words that matched, never the whole line: it may
hold a secret. The codes:
  DELETE     deletes or overwrites files or rows          ACCESS    sign-in, roles, permissions, file modes, security
                                                                    rules, a TLS check turned off
  SECRETS    tokens, passwords, keys, credentials         MONEY     prices, charges, refunds, invoices
  MIGRATION  migrations, schema changes, data imports     COMMAND   a command, query, path or page built from input,
  KILL       ends processes                                         an unpacked archive, the lookup of an executable
A plain file write (write_text, open 'w', writeFile) counts as DELETE: it overwrites the file.
It prefers a false alarm to a miss. Import it: find(repo, base, head, paths=None) -> [(code, path, line, what)], which
raises Fail on a git error: every caller counts that as sensitive.
Exit 0 NO, 3 YES, 2 a usage or git error (sensitive for the caller). Standard library only, plus git.
"""
import argparse
import re
import subprocess
import sys

if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())

if sys.platform == "win32":  # the console code page cannot carry every character a task or a hook holds
    for _s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

SHOWN = 3
CODES = ("DELETE", "ACCESS", "SECRETS", "MONEY", "MIGRATION", "COMMAND", "KILL")
# Test files and what a test folder holds (helpers, fixtures, snapshots). tempo_state.py builds NOT_PRODUCTION from it.
TESTS = (r"(^|/)[^/]*(_test\.[^/]+|\.test\.[^/]+|\.spec\.[^/]+|Test\.(java|kt))$|(^|/)test_[^/]*\.py$"
         r"|(^|/)(test|tests|__tests__|spec|integration_test|testdata|fixtures|__fixtures__|__snapshots__)/")
NEVER = re.compile(TESTS + r"|\.(md|markdown|rst|adoc|png|jpe?g|gif|svg|webp|ico|pdf|css|scss|sass|less|arb|po|pot|strings|xliff|lock|lockb|snap|map)$"
                   r"|(^|/)docs?/.*\.txt$|(^|/)LICENSE[^/]*$|(^|/)(package-lock\.json|pnpm-lock\.yaml|go\.sum)$|\.min\.js$"
                   r"|(^|/)(locales?|i18n|l10n|lang|translations)/.*\.(json|ya?ml|properties)$")
COMMENT = re.compile(r"^\s*(#(\s|!|$)|//|/\*|\*(\s|/|$)|--\s|<!--)")
MARKUP = re.compile(r"\.(jsx|tsx|html?|vue|svelte|erb|php|blade)$")
# A string of several words and no placeholder is text for a reader: the word lists skip it, the code patterns do not.
PROSE = re.compile(r"""(["'`])(?=[^"'`]*\s[^"'`]*\s)[^"'`{}$%\\=]*\1""")
JSX_TEXT = re.compile(r">[^<>{}]*(?=<|$)|^\s*[A-Z][\w,.' -]*[.!?]?\s*$")
ARIA_ROLE = re.compile(r"""\brole=(["'{]+)[\w -]+["'}]+|\btext-wrap:\s*balance""")


def words(*names):
    """Any of these words in an identifier split into its parts (`accessToken` reads `access_token`)."""
    return re.compile(r"(?<![a-z])(?:" + "|".join(names) + r")(?![a-z])")


# On the line with its reader's text taken out, camelCase split and in lower case.
WORDS = {
    "ACCESS": words(r"auth", r"oauth\d?", r"authn", r"authz", r"authenticat\w*", r"authori[sz]\w*", r"unauthori[sz]\w*", r"log_?(?:in|out)", r"sign_?(?:in|out|up)",
                    r"roles?", r"permissions?", r"privileges?", r"is_?admin", r"admins?", r"superuser", r"sudo", r"acls?", r"rbac",
                    r"session_?(?:id|key|cookie|store)", r"cookies?", r"csrf", r"xsrf", r"cors", r"jwt", r"saml", r"sso", r"mfa", r"totp", r"otp",
                    r"current_?user", r"can_?activate", r"grants?", r"revoke[ds]?", r"impersonat\w*", r"access_?(?:control|level|rights?)",
                    r"umask", r"chmod\w*", r"fchmod\w*", r"lchmod\w*", r"chown\w*", r"fchown\w*", r"icacls", r"setfacl", r"file_?modes?", r"st_mode", r"s_i[rwx]\w+",
                    r"set_?(?:readable|writable|executable|posix_?file_?permissions)", r"tenants?", r"firewall"),
    "SECRETS": words(r"passwords?", r"passwd", r"pwd_hash", r"passphrases?", r"passcodes?", r"secrets?", r"credentials?", r"creds",
                     r"(?:api|private|secret|access|signing|encryption|ssh|service|master|webhook)_?keys?", r"(?<!max_)(?<!input_)(?<!output_)tokens?",
                     r"bearer", r"authorization", r"key_?chain", r"key_?store", r"redact\w*", r"encrypt\w*", r"decrypt\w*", r"hmac", r"bcrypt", r"argon2\w*",
                     r"scrypt", r"cipher\w*", r"certificates?", r"webhook_?urls?"),
    "MONEY": words(r"prices?", r"pricing", r"charge[ds]?", r"charging", r"refund\w*", r"payments?", r"pay_?(?:outs?|roll|pal)", r"invoic\w*", r"currenc(?:y|ies)",
                   r"billing", r"billed", r"stripe", r"checkout_?session", r"amounts?", r"cents", r"discounts?", r"coupons?", r"tax(?:es)?", r"vat",
                   r"wallets?", r"iban", r"credit_?(?:cards?|notes?)", r"account_?balances?", r"balance_?(?:due|sheet|cents|amount)", r"(?:unit|total|gross|net)_?cost"),
    "MIGRATION": words(r"migrat\w*", r"schema_?versions?", r"db_?versions?", r"user_version", r"backfill\w*", r"on_?upgrade", r"on_?downgrade",
                       r"(?:add|remove|drop|rename|change|alter)_?(?:column|table|index|foreign_?key|constraint)s?", r"create_?table",
                       r"(?:data|bulk|file|csv|rows?)_?import\w*", r"import_?(?:data|files?|rows?|csv|records?|users?)", r"bulk_?(?:insert|create|load)\w*"),
}
# On the raw line, with the parts of an argument list joined ("git", "clean" reads `git clean`).
CODE = {
    "DELETE": re.compile(
        r"\bos\.(?:remove|unlink|rmdir|removedirs|replace|rename|renames|truncate|Remove|RemoveAll|Rename|Truncate)\b|\brmtree\b|\bshutil\.move\b"
        r"|\.(?:unlink|rmdir|truncate|rename(?:Sync|To)?|delete(?:Sync|OnExit|IfExists)?)\s*!?\(|\b(?:unlink|rm|rmdir|rename|truncate)(?:Sync)?\s*\("
        r"|\brimraf\b|\bemptyDir(?:Sync)?\b|\bremoveSync\b|\bfs\.remove\b|\bFileUtils\.(?:rm|mv|remove)\w*|\bFile\.(?:delete|unlink|rename)\b|\bdeleteRecursively\b"
        r"|\b(?i:delete|destroy|purge|wipe|erase)(?:_?\w*)\s*[!?]?\(|\w(?:Delete|Destroy|Purge|Wipe)\w*\s*\(|\.(?:destroy|destroy_all|delete_all|force_?[dD]elete)\b"
        r"|\bdrop(?:_?(?:table|column|database|collection|index|Table|Column|Database|Collection|Index|all|All))\b"
        r"|\b(?i:delete\s+from|truncate\s+table|drop\s+(?:table|column|database|index|schema|view|constraint)|replace\s+into|insert\s+or\s+replace|do\s+update\s+set|update\s+\S+\s+set)\b"
        r"|(?:^|[\s;&|(\[\"'`])rm\s+(?:-\w+|[\"'$/~.\w])|\bgit\b[^#]*?\b(?:clean|reset\s+--(?:hard|merge)|branch\s+(?:-\w+\s+)*-(?:D|d|f)\b|worktree\s+(?:remove|prune)|checkout\s+(?:--|-f)|"
        r"stash\s+(?:drop|clear)|push\b.*(?:--force|--delete|\s-f\b)|update-ref\s+-d)|\bbranch\s+-D\b|\breset\s+--hard\b|\bworktree\s+remove\b"
        r"|\bfind\b.*\s-delete\b|--delete\b|\bmv\s+-f\b|\bdd\s+.*\bof=|\bshred\b|\bRemove-Item\b|\bdel\s+/"
        r"|\bshutil\.copy\w*|\bcopy(?:file|File(?:Sync)?)\s*\(|\bFiles\.copy\b|\.removeItem\s*\(\s*at(?:Path)?\s*:|(?:[Dd]oc(?:ument)?|[Rr]ef(?:erence)?|[Cc]ollection)(?:\([^()]*\))?\.remove\s*\("
        r"|\.write_(?:text|bytes)\s*\(|\bopen\s*\((?:[^()]*(?:\([^()]*\)[^()]*)*[,\s])?\s*(?:mode\s*=\s*)?[\"']?[wx][bt]?\+?[\"']\s*[,)]|\b[wW]riteFile(?:Sync)?\s*\("
        r"|\bwriteAs(?:String|Bytes)(?:Sync)?\s*\(|\.write(?:Text|Bytes)\s*\(|\bFiles\.write(?:String)?\s*\("),
    "ACCESS": re.compile(r"\b0o?[0-7]{3}\b(?=\s*[,)])|\bmode\s*[=:]\s*(?:0o?[0-7]{3}|\"[0-7]{3,4}\")|@(?:PreAuthorize|Secured|RolesAllowed|PermitAll|login_required)\b"
                         r"|^\s*permissions:|\bAccess-Control-Allow|\b(?:GRANT|REVOKE)\s+\w+"
                         r"|\b(?i:(?:create|alter|drop)\s+policy|row\s+level\s+security)\b|\bverify\s*=\s*False\b|\brejectUnauthorized\s*:\s*false\b|\bInsecureSkipVerify\s*:\s*true\b"),
    "SECRETS": re.compile(r"-----BEGIN |\bprocess\.env\.\w*(?:KEY|TOKEN|SECRET|PASS)|(?<![\w.])\.env\b(?!\.example)|\bAKIA[0-9A-Z]{8}"),
    "MIGRATION": re.compile(r"\b(?i:alter\s+table|create\s+(?:unique\s+)?(?:table|index)|add\s+column|rename\s+column|pragma\s+user_version|load\s+data)\b"
                            r"|\bCOPY\s+\S+\s+(?:FROM|\()|\bSCHEMA(?:_VERSION)?\s*=\s*\d"),
    "COMMAND": re.compile(
        r"\bsubprocess\b|\bos\.(?:system|popen|exec\w+|spawn\w+|posix_spawn\w*|startfile)\b|\bPopen\b|\bshell\s*[=:]\s*[Tt]rue\b|\bcreate_subprocess_\w+|\bchild_process\b"
        r"|(?<![.\w])(?:exec|execSync|execFile|execFileSync|eval|system|passthru|shell_exec|proc_open|popen|spawn|spawnSync|fork)\s*\(|\bexeca\b|\bnew Function\s*\("
        r"|\bProcess\.(?:run|runSync|start)\b|\bProcessBuilder\b|\bgetRuntime\(\)|\bexec\.(?:Command|LookPath)\w*|\bLookPath\b|\bsyscall\.Exec\b|\bOpen3\.|\bKernel\.(?:system|exec|spawn)\b"
        r"|\bshutil\.which\b|(?<![.\w])which\s*\(|\bcommand\s+-v\b|\bfind_executable\b|(?:^|[;&|]\s*)\s*eval\s|\b(?:ba|z)?sh\s+-c\b|\bxargs\b|%x[\[({]|\bInvoke-Expression\b"
        r"|\b(?:SELECT|INSERT|UPDATE|DELETE|WHERE|VALUES|FROM)\b.*(?:\$\{|#\{|\{\w|%s?[\"']\s*%|[\"']\s*(?:\+|\.)\s*\$?\w|\$\w)"
        r"|\b(?:raw|rawQuery|execute|executemany|query|\$queryRawUnsafe|\$executeRawUnsafe)\s*\(\s*(?:f[\"']|`[^`]*\$\{|[\"'][^\"']*[\"']\s*(?:\+|%|\.format)|\w[\w.]*\s*(?:\+|%|\.format\b))"
        r"|\b(?:where|having|joins|order|find_by_sql)\s*\(?\s*(?:\"[^\"]*#\{|`[^`]*\$\{)|\b(?i:extract_?all)\s*\(|\bunpack_archive\b"
        r"|\b(?:join|joinpath|resolve|Path|path|open|openSync|readFile\w*|writeFile\w*|sendFile|File|include|require|redirect)\s*\([^)]*\b(?:req|request|params|argv|args|input|user_?[iI]nput|query|body|filename|fileName)\b"
        r"|\bdangerouslySetInnerHTML\b|\binnerHTML\s*=|\bv-html\b|\bpickle\.loads?\b|\byaml\.load\b|\bunserialize\s*\(|\bMarshal\.load\b|\breadObject\s*\("),
    "KILL": re.compile(r"\bos\.kill(?:pg)?\b|\bkillpg\b|\.(?:kill|killSync|terminate|destroyForcibly|send_signal)\s*\(|\btaskkill\b|\bTerminateProcess\b|\bpkill\b|\bkillall\b"
                       r"|\bprocess\.kill\b|\bSIG(?:KILL|TERM|INT|HUP|QUIT)\b|\bsyscall\.Kill\b|(?:^|[\s;&|(\[\"'])kill\s+(?:-|\"?\$|%|\d)|\bStop-Process\b|\bposix_kill\b|\bProcess\.kill\w*"),
}
PATHS = {"ACCESS": re.compile(r"\.rules(\.json)?$"),  # Firestore, Storage and Realtime Database security rules
         "MIGRATION": re.compile(r"(^|/)(migrations?|migrate|alembic|flyway|liquibase)/|(^|/)V\d[\d_.]*__[^/]+\.sql$|(^|/)schema\.(sql|rb|prisma)$")}
JOINED = re.compile(r"""["'],\s*["']""")
CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


class Fail(Exception):
    """git could not say what changed: the caller counts the change as sensitive."""


def in_line(path, text):
    """[(code, the words that matched)] of one changed line, each code once."""
    if COMMENT.match(text):
        return []
    said = PROSE.sub('""', ARIA_ROLE.sub("", text))
    if MARKUP.search(path):
        said = JSX_TEXT.sub(">", said)
    said, joined = CAMEL.sub("_", said).lower(), JOINED.sub(" ", text)
    out = []
    for code in CODES:
        m = (code in CODE and CODE[code].search(joined)) or (code in WORDS and WORDS[code].search(said))
        if m:
            out.append((code, " ".join(m.group(0).split())[:60]))
    return out


def lines(repo, base, head, paths=None, modes=None):
    """[(path, line, "+" or "-", text)] of the change, test files and docs left out. A file whose mode changed, or that is
    new and executable, has no line that says so: `modes`, a list, gets its (path, what)."""
    if str(base).startswith("-") or str(head).startswith("-"):
        raise Fail("a commit does not start with '-'")
    cmd = ["git", "-C", str(repo), "-c", "core.quotePath=false", "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-relative", "-U0", "--inter-hunk-context=0",
           "--src-prefix=a/", "--dst-prefix=b/", str(base), str(head), "--", *(f":(top,literal){p}" for p in paths or ())]
    try:
        r = subprocess.run(cmd, capture_output=True)
    except (OSError, ValueError) as e:
        raise Fail(str(e))
    if r.returncode:
        raise Fail((r.stderr.decode("utf-8", "replace").strip() or "git diff failed").splitlines()[0])
    out, old, new, left = [], "", "", [0, 0]
    at, whole, was = [0, 0], "", ""
    for line in r.stdout.decode("utf-8", "replace").split("\n"):
        if left[0] or left[1]:  # inside a hunk: its header says how many lines it has, whatever they start with
            side = {"-": 0, "+": 1}.get(line[:1])
            if side is None:
                if not line.startswith("\\"):  # a context line stands on both sides; "\ No newline ..." on none
                    at, left = [n + 1 for n in at], [n - 1 for n in left]
                continue
            path = new if new != "/dev/null" else old
            if not NEVER.search(path):
                out.append((path, at[side], line[0], line[1:]))
            at[side] += 1
            left[side] -= 1
        elif line.startswith("diff --git "):
            pair = line[11:]  # `a/<path> b/<path>`, both in quotes when the name needs it
            whole, was = pair[:len(pair) // 2].strip('"')[2:], ""
        elif line.startswith("old mode "):
            was = line[9:].strip()
        elif modes is not None and (line.startswith("new mode ") or line == "new file mode 100755") and not NEVER.search(whole):
            modes.append((whole, f"file mode {was} to {line[9:].strip()}" if was else "a new executable file"))
        elif line.startswith(("--- ", "+++ ")):
            name = line[4:].rstrip("\t")
            name = name[1:-1] if name.startswith('"') else name
            name = name if name == "/dev/null" else name[2:]
            old, new = (name, new) if line[0] == "-" else (old, name)
        elif m := re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line):
            at, left = [int(m[1]), int(m[3])], [int(m[2] or 1), int(m[4] or 1)]
    return out


def find(repo, base, head, paths=None):
    """[(code, path, line, what)] of the change base..head: file modes, then the lines in the order of the diff. Raises Fail on a git error."""
    out, seen, modes = [], set(), []
    changed = lines(repo, base, head, paths, modes)
    out += [("ACCESS", path, 1, what) for path, what in modes]
    for path, n, sign, text in changed:
        hits = in_line(path, text)
        for code, rule in PATHS.items():
            if (code, path) not in seen and rule.search(path):
                seen.add((code, path))
                hits = [(code, "a security rules file" if code == "ACCESS" else "a migration or schema file"), *(h for h in hits if h[0] != code)]
        out += [(code, path, n, f"{'removed: ' if sign == '-' else ''}{what}") for code, what in hits]
    return out


def codes(hits):
    return [c for c in CODES if any(h[0] == c for h in hits)]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", required=True)
    p.add_argument("--base", required=True)
    p.add_argument("--head", required=True)
    p.add_argument("--paths", nargs="*")
    a = p.parse_args(argv)
    if a.paths is not None and not a.paths:
        p.error("--paths names no file")
    try:
        hits = find(a.repo, a.base, a.head, a.paths)
    except Fail as e:
        print(f"tempo_sensitive: {e}: count the change as sensitive", file=sys.stderr)
        return 2
    count = {}
    for code, path, n, what in hits:
        count[code, path] = count.get((code, path), 0) + 1
        if count[code, path] <= SHOWN:
            print(f"SENSITIVE: {code} {path}:{n} | {what}")
    for (code, path), n in count.items():
        if n > SHOWN:
            print(f"SENSITIVE: {code} {path} ... and {n - SHOWN} more")
    print(f"SENSITIVE: YES ({', '.join(codes(hits))})" if hits else "SENSITIVE: NO")
    return 3 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
