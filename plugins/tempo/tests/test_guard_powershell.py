"""hooks/read_powershell.py: the pushes and detached starts the guards find in a command of the PowerShell tool (#379).

Run: python3 -m unittest discover -s <plugin>/tests -p test_guard_powershell.py
"""
import base64
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
import guard_push  # noqa: E402
import guard_spawn  # noqa: E402
from read_powershell import Reading  # noqa: E402

ENCODED = base64.b64encode("git push origin develop".encode("utf-16-le")).decode()


class Pushes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.repo, True)
        subprocess.run(["git", "init", "-q", "-b", "develop", cls.repo], check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i"],
                       cwd=cls.repo, check=True)
        cls.git_dir = cls.repo + "/git"  # a repo whose folder has the name of a program
        shutil.copytree(cls.repo + "/.git", cls.git_dir + "/.git")

    def bad(self, command):
        return guard_push.bad_pushes(Reading(command).shell, self.repo, bases=frozenset({"develop"}))

    def test_denied_in_a_tempo_session(self):
        for command in (
            "git push origin develop",
            "git push",
            "git push origin HEAD:develop 2>&1 | Out-String",
            "git push --force origin feat/x",
            "git push origin --delete feat/x",
            "git push origin $branch",
            "git push origin $(git branch --show-current)",
            "Set-Location $dir; git push origin feat/x",
            "git status; git push origin develop",
            "git pu`sh `\n  origin `\r\n  develop",
            "git push origin 'develop'",
            "$out = git push origin develop",
            "if ($ok) { git push origin develop } else { 'no' }",
            "if ($ok) { 'yes' } git push origin develop",
            "Write-Host \"$(git push origin develop)\"",
            r"& 'C:\Program Files\Git\cmd\git.exe' push origin develop",
            r"$git = 'C:\Git\git.exe'; & $git push origin develop",
            "& (Get-Command git).Source push origin develop",
            "$a = @('push', 'origin', 'develop'); git @a",
            "git --% push origin develop",
            "iex 'git push origin develop'",
            "'git push origin develop' | Invoke-Expression",
            "powershell -NoProfile -ExecutionPolicy Bypass -Command \"git push origin develop\"",
            "pwsh -c { git push origin develop }",
            "powershell.exe -enc " + ENCODED,
            "cmd /c \"git status && git push origin develop > nul 2>&1\"",
            "cmd.exe /d /c git push origin develop",
            "bash -c 'git push origin develop'",
            "Start-Process git -ArgumentList 'push','origin','develop' -Wait -NoNewWindow",
            "Start-Process -Wait -FilePath git.exe -Args \"push origin develop\"",
            "Start-Process powershell -Wait '-Command \"git push origin develop\"'",
            "Start-Job { git push origin develop } | Wait-Job",
            "$r['x'] = git push origin develop", "$r[$i] = git push origin develop",
            "$o, $e = git push origin develop", "$a = $b = git push origin develop",
            "@{ out = git push origin develop }", "[pscustomobject]@{ A = 1; B=git push origin develop }",
            "& { param($b) git push origin develop } x", "return git push origin develop",
            "foreach ($l in git push origin develop) { $l }",
            "& { param($b = 'feat/x') git push origin $b } develop",
            "$b = 'feat/x'; $b, $c = Get-Names; git push origin $b",
            "$a = @('push','origin'); $a += 'develop'; git @a",
            "$b = 'develop'; $refs = @('push','origin',$b); git @refs",
            "$refs = @('push','origin',$branch); git @refs",
            "$c = 'git push origin '; $c += 'develop'; iex $c",
            "$p=@{FilePath='git';ArgumentList='push origin develop';Wait=$true}; Start-Process @p",
            "$git = (Get-Command git).Source; & $git push origin develop",
            "$git = \"$env:ProgramFiles\\Git\\cmd\\git.exe\"; & $git push origin develop",
            "& (Join-Path $g 'git.exe') push origin develop",
            "git push origin tempo/git", "git push origin tempo/T-1/bash", f"git -C {self.git_dir} push",
            "nohup git.exe push origin tempo/git", r"timeout.exe 5 C:\x\git.exe push origin develop",
            "nice git.exe push origin develop",
            "function f($b = 'feat/x') { git push origin $b }; f develop",
            "$t = @{ (@()) = 1 }; git push origin develop",
            "$p = @{FilePath='git'; ArgumentList='push origin develop'}; $p += @{Wait=$true}; Start-Process @p",
            r"cmd /c if exist C:\git git push origin develop", "cmd /c 'if \"%x%\"==\"\" git push origin develop'",
            "cmd /c for %b in (a b) do git push origin develop",
            "cmd /c 'for %b in (a b) do git push origin develop'",
        ):
            with self.subTest(command):
                self.assertTrue(self.bad(command))

    def test_allowed(self):
        for command in (
            "git push origin feat/x",
            "git push -u origin feat/x 2>&1 | Tee-Object -FilePath push.log",
            "git push origin feat/x > push.log",
            "cmd /c \"git push origin feat/x > nul\"",
            "Push-Location $env:TEMP; Get-ChildItem; Pop-Location; git push origin feat/x",
            "git push \"--force-with-lease=feat/x:$(gh pr view 1 --json headRefOid --jq .headRefOid)\" origin feat/x",
            "git commit -m 'then git push origin develop'",
            "git commit -m @'\nit's done;\ngit push origin develop\n'@\ngit log -1",
            "Write-Output \"never run `\"git push origin develop`\"\"",
            "# git push origin develop\ngit status",
            "Get-Content log.txt | Select-String 'git push origin develop'",
            "git log --oneline develop..HEAD",
            "npm run push",
            "$a = @('push','origin'); $a += 'feat/x'; git @a", "git push origin feat/git",
            "$t = @{ push = 'develop'; git = 1 }; git status",
        ):
            with self.subTest(command):
                self.assertEqual(self.bad(command), [])


    def test_gh_stack(self):
        for command, denied in (
            ("gh stack push", True),
            ("gh stack submit", True),
            ("& gh.exe stack sync", True),
            (r"& 'C:\Program Files\GitHub CLI\gh.exe' stack submit", True),
            ("cmd /c gh stack sync", True),
            ("bash -c 'gh stack sync'", True),
            ("timeout 60 gh.exe stack sync", True),
            ("pwsh -c { gh stack submit }", True),
            ("gh stack link feat/a develop", True),
            ("gh stack link $branch feat/a", True),
            ("Set-Location $dir; gh stack link feat/a", True),
            ("gh stack link --base develop feat/a feat/b", False),
            ("gh stack link 10 20", False),
            ("gh stack view", False),
            ("gh stack push --help", False),
            ("Write-Host 'gh stack push'", False),
        ):
            with self.subTest(command=command):
                self.assertEqual(bool(self.bad(command)), denied)
        self.assertEqual(guard_push.bad_pushes(Reading("gh stack submit").shell, self.repo), [])  # no tempo/ branch

    def test_gh_stack_behind_a_wrapper_keeps_the_push(self):
        for command in (  # a ref that ends in /gh, next to a branch named stack, is not the gh program
            "timeout 60 git push origin tempo/gh stack",
            "env git push origin tempo/gh stack",
            "timeout 60 git push origin HEAD:tempo/gh stack",
            "env -S 'git push origin' tempo/gh stack",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.bad(command))
                self.assertTrue(guard_push.bad_pushes(Reading(command).shell, self.repo))  # outside a session too
        self.assertTrue(self.bad("env git push origin +feat/gh stack"))

    def test_gh_stack_behind_a_wrapper_named_with_exe(self):
        for command in ("env.exe gh.exe stack push", "timeout.exe 60 gh stack sync", "sudo -u git gh.exe stack push",
                        "sudo -u gh gh.exe stack push"):
            with self.subTest(command=command):
                self.assertEqual(len(self.bad(command)), 1)

class Starts(unittest.TestCase):
    def test_denied(self):
        for command in (
            "Start-Process node server.js",
            "$p = Start-Process -FilePath node -ArgumentList server.js -PassThru",
            "Start-Process node -Wait:$false",
            "saps node", "start notepad",
            r"Microsoft.PowerShell.Management\Start-Process node",
            "& Start-Process node",
            "Start-Job { npm start }", "Start-Job -ScriptBlock { npm start } | Out-Null",
            "Start-ThreadJob { npm start }",
            "Invoke-Command -ScriptBlock { npm start } -AsJob",
            "npm start &", "cd app; npm start & Get-Date",
            "if ($x) { Start-Process node }",
            "powershell -Command \"Start-Process node\"",
            "cmd /c start /b node server.js", "cmd /c 'start \"\" \"C:\\My App\\a.exe\"'",
            "bash -c 'npm start &'",
            "[System.Diagnostics.Process]::Start('node', 'server.js')",
            "[void][System.Diagnostics.Process]::Start('node')", "[void] [Diagnostics.Process]::Start('node')",
            "$h['a'] = Start-Process node -PassThru", "$x, $y = Start-Process node", "@{ a = Start-Process node }",
            "param($p) Start-Process node", "return npm start &", "$h[1] = npm start &",
            "$p = @{FilePath='node'}; Start-Process @p", "$p = @{FilePath='node'; Wait=$false}; Start-Process @p",
            "Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine='node'}",
        ):
            with self.subTest(command):
                self.assertTrue(guard_spawn._powershell_start(command, False))

    def test_allowed(self):
        for command in (
            "Get-ChildItem -Recurse | Where-Object { $_.Length -gt 1MB } | Select-Object Name",
            "Get-Help Start-Process -Full", "Get-Command Start-Job", "Select-String -Pattern 'Start-Process' -Path *.ps1",
            "npm test 2>&1", "npm test && npm run lint", "npm run build *> build.log",
            "& 'C:\\Program Files\\nodejs\\node.exe' --version", "& ./build.ps1",
            "git commit -m 'Start-Job & Start-Process'", "Invoke-WebRequest 'http://localhost/?a=1&b=2'",
            "Start-Process npm -ArgumentList 'test' -Wait", "cmd /c start /wait setup.exe", "cmd /c \"dir & echo ok\"",
            "start https://example.com",
            "return & git status", "function f { return & git status }", "exit & git status",
            "[pscustomobject]@{ Node = & node --version; Npm = & npm -v } | ConvertTo-Json",
            "@{\n  Node = & node --version\n  'n p' =& npm -v\n  start = 1; exit = 2 }",
            "$h['v'] = & node --version", "$h[$k] += & node --version", "$a, $b = & git status", "$a = $b = & git status",
            "& { param($p) & $p status } git", "[CmdletBinding()] param($p) & $p status",
            "foreach ($f in & git diff --name-only) { $f }",
            "$p=@{FilePath='npm';ArgumentList='test';Wait=$true}; Start-Process @p",
            "$p = [ordered]@{\n FilePath = 'npm'\n}\n$p.Wait = $true\n$p['ArgumentList'] = 'test'\nStart-Process @p",
            "$p = @{FilePath='npm'}; $p += @{Wait=$true}; Start-Process @p",
            "# Start-Process node\nGet-Date",
            "$env:TEMPO_ALLOW_DETACH=1; Start-Process node",
            "python3 C:/p/tempo_procs.py start --task T-001 --label web -- 'npm start &'",
        ):
            with self.subTest(command):
                self.assertIsNone(guard_spawn._powershell_start(command, False))

    def test_a_watcher_alone_may_run_in_the_background(self):
        watch = "& 'C:\\Program Files (x86)\\python.exe' 'C:\\p\\tempo_ci.py' watch --task C:\\r\\.tempo\\T-001"
        self.assertIsNone(guard_spawn._powershell_start(watch, True))
        self.assertIsNone(guard_spawn._powershell_start("cd C:\\r; " + watch + " 2>&1", True))
        for command in ("npm test", watch + "; npm test", watch + " | Out-Null", watch + " > w.log"):
            with self.subTest(command):
                self.assertEqual(guard_spawn._powershell_start(command, True), "run_in_background")


if __name__ == "__main__":
    unittest.main()
