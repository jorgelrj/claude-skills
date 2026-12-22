"""Shell scripts Claude Code cannot check and stops with a permission prompt, though they remove nothing (#319).

Each PROMPTS command came back as a permission denial from a real `claude -p` session (2.1.356, bypassPermissions, no
hooks of ours but one that pins the command), and each PASSES command ran. An unattended worker waits on such a prompt, so the
guard denies the first kind and must let the second through.

Run: python3 -m unittest discover -s <plugin>/tests -p test_guard_shell_script.py -v
"""
import unittest

import test_guard_cli_prompts_repro as repro

RM = "echo 'rm -rf x'\n"
PROBE = "cat > /w/p.py <<'EOF'\nr = ['rm -rf \"$D\"', 'rm -f x']\nprint(len(r))\nEOF\npython3 -B /w/p.py\n"
REPORTED = (r'''zsh -fc 'J=$(printf "a\nb"); P=$J; echo "${x:-"it'"'"'s"}"; for j in ${(f)J}; do echo "[$j]"; done; '''
            r'''echo "${x:-"a # b"}" ${(f)P}; function f { echo in-f; }; f' ''')

PROMPTS = (
    PROBE + REPORTED, RM + REPORTED,
    RM + "zsh -fc 'echo \"${x:-\"a # b\"}\" ${(f)P}'", RM + "zsh -fc 'echo \"${x:-\"a b\"}\" $P'",
    RM + "zsh -fc 'echo ${(f)P} ${(j:,:)P}'", RM + "env -i zsh -fc 'echo ${(f)P} ${(j:,:)P}'",
    "git rm -h; zsh -fc 'echo ${(f)P} ${(j:,:)P}'", "env -i zsh -fc 'D=/x/; echo ${${D}%/}'",
    # a nested expansion prompts with no rm in the command at all
    "D=/x/; echo ${${D}%/}", 'D=/x/; echo "${${D}%/}"', "echo ${$(echo a/)%/}", "D=/x/; cat <<EOF\n${${D}%/}\nEOF",
    "zsh -fc 'D=/x/; echo ${${D}%/}'", "zsh -fc 'D=/x/; echo \"${${D}%/}\"'", "zsh -fc 'echo ${$(echo a/)%/}'",
)
PASSES = (
    PROBE, REPORTED, PROBE + "zsh -fc 'echo hi'", RM + "bash -c 'echo hi'", "bash -c 'rm -f /w/one.txt'",
    RM + "zsh -fc 'f() { echo in-f; }; f'", RM + "bash -c 'J=$(printf a); for j in $J; do echo \"$j\"; done'",
    "echo 'use ${${D}%/} here'", "cat <<'EOF'\n${${D}%/}\nEOF", "echo ${x:-${HOME}}", "bash -c 'echo ${x:-${HOME}}'",
    "python3 -c 'print(\"${${D}%/}\")'", "zsh -fc 'D=/x/; echo ${D%/}'", "printf '%s\\n' 'fix ${${D}%/}; rm -rf x'",
    "zsh -fc 'echo \"${x:-\"a # b\"}\" ${(f)P}'",
    RM + """bash -c 'echo "${A:-"b c"}" $P'""", """git rm -h; bash -c 'echo "${A:-"b c"}" $P'""",
    "echo --rm img; zsh -fc 'echo ${(f)P} ${(j:,:)P}'",
    # what the reason tells the agent to do instead
    "cat > /w/p.zsh <<'EOF'\necho \"${x:-\"a # b\"}\" ${(f)P}\nD=/x/; echo ${${D}%/}\n# rm -rf x\nEOF\nzsh -f /w/p.zsh",
)


class GuardShellScript(unittest.TestCase):
    setUp = repro.GuardCliPrompts.setUp
    run_py = repro.GuardCliPrompts.run_py
    claim = repro.GuardCliPrompts.claim
    reason = repro.GuardCliPrompts.reason
    open_task = repro.GuardCliPrompts.open_task

    def test_what_claude_code_prompts_for_is_denied_with_a_rewrite(self):
        self.open_task()
        for cmd in PROMPTS:
            with self.subTest(cmd=cmd):
                reason = self.reason(cmd)
                self.assertIsNotNone(reason)
                self.assertIn("Do not ask the user", reason)

    def test_the_reported_probe_is_told_to_run_from_a_file(self):
        self.open_task()
        self.assertIn("python3 <file>", self.reason(PROBE + REPORTED))

    def test_what_claude_code_runs_passes(self):
        self.open_task()
        for cmd in PASSES:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.reason(cmd))

    def test_scripts_inside_scripts_and_substitutions_are_read(self):
        self.open_task()
        for cmd in ("""bash -c "zsh -fc 'echo \\${\\${D}%/}'" """, "x=\"$(zsh -fc 'echo ${${D}%/}')\"",
                    "timeout 5 zsh -fc 'echo ${${D}%/}'"):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.reason(cmd))

    def test_allow_rm_lets_a_script_through(self):
        self.open_task()
        self.assertIsNone(self.reason("TEMPO_ALLOW_RM=1 " + "bash -c 'echo \"${x:-\"a b\"}\"; rm -f /w/x'"))

    def test_outside_a_tempo_session_nothing_is_denied(self):
        for cmd in PROMPTS:
            self.assertIsNone(self.reason(cmd))


if __name__ == "__main__":
    unittest.main()
