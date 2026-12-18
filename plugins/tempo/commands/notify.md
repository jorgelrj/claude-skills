---
description: Set up and check the alerts TEMPO sends when a run waits on you (Pushover, Slack, desktop): send a test, install the scheduled reminders, show status, list or dismiss waits.
argument-hint: test | install [--every MIN] | uninstall | status | list | dismiss <task> | preview <task>
---

TEMPO notify: $ARGUMENTS

1. Load the TEMPO `triage-rubric` skill (listed as `tempo:triage-rubric` when installed as a plugin). Do not load the `orchestrator` skill: this command only runs one script. `<orch>` is the rubric's skill directory with `/../orchestrator` after it; resolve it to an absolute path once. Write it out in full in every command; never keep it in a shell variable (zsh does not split it into words).
2. Run `python3 <orch>/scripts/tempo_notify.py <the words above>` from the current repo, and show me exactly what it printed. The words are one of `test`, `install [--every MIN] [--scheduler launchd|systemd|cron] [--dry-run]`, `uninstall`, `status`, `list [--json]`, `dismiss <task-dir or task-id>`, `preview <task-dir or task-id>`. A task id that two repos share needs the task folder (`dismiss <path>/.tempo/T-001`) when both wait; the script lists the folders when it cannot tell, so show me them and ask which. With no words, run `status`.
3. Do not edit the notify file or any config for me, and do not print a secret. IF the output says a channel failed or `install` warns that a secret reaches only the alert at `wait` time, THEN tell me in one line what to change (put the secret in `~/.config/tempo/notify.yaml`); the README's Notifications section has the setup steps.
