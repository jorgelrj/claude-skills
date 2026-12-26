#!/usr/bin/env python3
"""TEMPO notifier scheduler: runs `tempo_notify.py tick` every few minutes without a Claude session. Standard library only.

Reached as `tempo_notify.py install|uninstall|status`; this module holds the code.

Usage: tempo_notify.py <command> [args]
  install   [--label L] [--every MIN] [--scheduler launchd|systemd|cron] [--dry-run]
                                        write the shim and the job (macOS launchd; Linux systemd user timer or cron);
                                        --every defaults to notify.tick_minutes (5); cron takes only an interval it expresses exactly
                                        (1 2 3 4 5 6 10 12 15 20 30 60 120 180 240 360 480 720 1440); --dry-run prints and changes nothing
  uninstall [--label L] [--scheduler launchd|systemd|cron]
                                        remove the job and the shim
  status    [--label L]                 installed or not, the scheduler, the last tick time, a WARN for each secret the job
                                        cannot see, and every receipt that could not be cancelled
--label names the launchd job (default tempo.notify); the systemd units are tempo-notify.service/.timer and the cron line
ends `# tempo-notify`. Without --scheduler: darwin uses launchd; Linux uses a systemd user timer when `systemctl --user`
answers, else cron; anywhere else `install` refuses, writes nothing and prints `<python> <tempo_notify.py> tick` to schedule by hand.

The job runs `<python> <cache>/notify/tick.py`. The shim reads <cache>/notify/runner.json (rewritten by every notifier run), so
a plugin update does not break the job; it falls back to the path baked at install and logs `runner: <path> missing`.
The job env holds PATH, HOME and, when set at install, TEMPO_CACHE, TEMPO_MACHINE_FILE, TEMPO_LOCK_DIR,
TEMPO_CHECKOUT_STORE, XDG_CONFIG_HOME, TEMPO_NOTIFY_FILE, TEMPO_PUSHOVER_API, TEMPO_SLACK_API and TEMPO_NOTIFY_NOW. Secrets are never copied into it: they must sit in the user notify file (status and install warn otherwise).
"""
import argparse
import datetime as dt
import json
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_notify_channels as channels  # noqa: E402
import tempo_procs  # noqa: E402
import tempo_python  # noqa: E402

LABEL = "tempo.notify"
UNIT = "tempo-notify"
CRON_MARK = "# tempo-notify"
SCHEDULERS = ("launchd", "systemd", "cron")
BAKED_ENV = ("TEMPO_CACHE", "TEMPO_MACHINE_FILE", "TEMPO_LOCK_DIR", "TEMPO_CHECKOUT_STORE", "XDG_CONFIG_HOME",
             "TEMPO_NOTIFY_FILE", "TEMPO_PUSHOVER_API", "TEMPO_SLACK_API", "TEMPO_NOTIFY_NOW")
SECRET_VARS = ("TEMPO_PUSHOVER_USER_KEY", "TEMPO_PUSHOVER_APP_TOKEN", "TEMPO_SLACK_WEBHOOK_URL", "TEMPO_SLACK_BOT_TOKEN")
NO_CRONTAB_CMD = "(exit 127)"
SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tempo_notify.py")
STAMP = "%Y-%m-%d %H:%M"

SHIM = '''#!/usr/bin/env python3
"""TEMPO notifier shim, written by `tempo_notify.py install`. Runs `tick` of the newest plugin version. Standard library only."""
import datetime
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BAKED = (%(script)s, %(python)s)


def main():
    pairs = []
    try:
        with open(os.path.join(HERE, "runner.json"), encoding="utf-8") as f:
            rec = json.load(f)
        pairs.append((str(rec["script"]), str(rec.get("python") or sys.executable)))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    pairs.append(BAKED)
    for script, python in pairs:
        if os.path.exists(script):
            if not os.path.exists(python):
                python = sys.executable
            return subprocess.call([python, script, "tick"], stdin=subprocess.DEVNULL)
    try:
        with open(os.path.join(HERE, "tick.log"), "a", encoding="utf-8") as f:
            f.write("%%s runner: %%s missing\\n" %% (datetime.datetime.now().strftime("%%Y-%%m-%%d %%H:%%M"), BAKED[0]))
    except OSError:
        pass
    return 1


if __name__ == "__main__":
    sys.exit(main())
'''


# ---------------------------------------------------------------- helpers

def run(cmd, timeout=60, **kw):
    try:
        if "input" not in kw:
            kw["stdin"] = subprocess.DEVNULL
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 127, "", str(e))


def cache_dir():
    return Path(os.environ.get("TEMPO_CACHE") or Path.home() / ".cache" / "tempo")


def ndir():
    return cache_dir() / "notify"


def shim_path():
    return ndir() / "tick.py"


def user_file():
    given = os.environ.get("TEMPO_NOTIFY_FILE")
    if given:
        return Path(given).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg).expanduser() if xdg else Path.home() / ".config") / "tempo" / "notify.yaml"


def plist_path(label):
    return Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"


def unit_dir():
    return Path.home() / ".config" / "systemd" / "user"


def say(text=""):
    print(text)


def repo_here():
    cwd = os.getcwd()
    r = run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], timeout=15)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else cwd


def settings():
    """{"notify", "sources", "notes", "error"} (`notes`: the `warnings` list of `notify-settings`) from `notify-settings` without --reveal; the defaults and `error` when it cannot be read."""
    try:
        j = json.loads(tempo_procs.cfg(repo_here(), "notify-settings"))
        if not isinstance(j.get("notify"), dict):
            raise ValueError("no notify block")
        notes = [str(w) for w in (j.get("warnings") or []) if w]
        return {"notify": j["notify"], "sources": j.get("sources") or {}, "notes": notes,
                "slack_env": j.get("slack_env") if isinstance(j.get("slack_env"), dict) else {},
                "project": j.get("project") or repo_here(), "error": None}
    except Exception as e:
        why = (getattr(e, "stderr", None) or str(e) or type(e).__name__).strip().splitlines()
        return {"notify": {}, "sources": {}, "notes": [], "slack_env": {}, "project": repo_here(), "error": (why[-1] if why else type(e).__name__)[:300]}


def warnings(s):
    """One WARN line per Pushover secret the scheduled job cannot see (env var or ${env:NAME}), then, for a repo whose Slack is its
    own inline setting, one per env-referenced Slack key (`slack_env`), saying whether Slack still sends without it.
    A named destination's lines come from `destination_warnings`."""
    n = s["notify"]
    active = set(channels.active(n)) if n else set()
    out = []
    for key, src in sorted(s["sources"].items()):
        ch = key.split(".")[0]
        if ch not in active or ch == "slack":
            continue
        if src.startswith("env:"):
            where = f"env {src[4:]}"
        elif src.startswith("envref:"):
            where = "${env:" + src[7:] + "}"
        else:
            continue
        out.append(f"WARN: notify.{key} comes from {where}, which the scheduled job does not have: "
                   f"reminders will skip {ch}; put it in {user_file()}")
    slack = (n or {}).get("slack") or {}
    env = s.get("slack_env") or {}
    if env and not slack.get("destination") and (n or {}).get("enabled") is not False and slack.get("enabled") is not False:
        project = s.get("project") or repo_here()
        left = channels.slack_mode({**n, "slack": {**slack, **{k: None for k in env}}})
        tail = f"still reach Slack without it" if left else f"send nothing to Slack"
        for key in ("webhook_url", "bot_token", "channel", "mention"):
            if key in env:
                out.append(f"WARN: notify.slack.{key} comes from ${{env:{env[key]}}}, which the scheduled job does not have: "
                           f"reminders and digests for {project} {tail}; put it in {project}/.tempo/config.local.yaml")
    return out


def known_projects():
    """The settings of each project TEMPO knows: the current repo and the project of each registered task folder
    (deduplicated; a folder that is gone is skipped). Returns (settings list, sorted roots of the folders whose settings could not be read)."""
    out, unread, seen_dirs, seen_projects = [], [], set(), set()
    import tempo_state  # inside: only this command reads the task list
    unreadable = []
    tempo_state.tasks(unreadable=unreadable)  # a task that cannot be read still has a project
    dirs = [repo_here(), *tempo_state.folders(), *(folder for folder, _ in unreadable)]
    for d in dirs:
        if not Path(d).exists():
            continue
        top = run(["git", "-C", str(d), "rev-parse", "--show-toplevel"], timeout=15)  # many task folders, one repo: one call
        key = top.stdout.strip() if top.returncode == 0 and top.stdout.strip() else str(Path(d).resolve())
        if key in seen_dirs:
            continue
        seen_dirs.add(key)
        try:
            j = json.loads(tempo_procs.cfg(d, "notify-settings"))
        except Exception:
            unread.append(key)  # e.g. a config the schema refuses: this repo's destination is unknown
            continue
        if not isinstance(j, dict):
            unread.append(key)
            continue
        project = j.get("project")
        if project:
            if project in seen_projects:
                continue
            seen_projects.add(project)
        out.append(j)
    return out, sorted(unread)


def destination_warnings():
    """WARN lines per named Slack destination: one for each that no known repo names, one for each secret that is only in the env.
    Nothing when the user notify file is missing, holds no destination or cannot be read."""
    try:
        d = json.loads(tempo_procs.cfg(repo_here(), "notify-destinations"))
        dests = d.get("destinations") or {}
        where = d.get("file") or str(user_file())
        if not isinstance(dests, dict) or not dests:  # `errors` alone (an unset ${env:NAME}) does not silence the rest
            return []
        used = set()
        projects, unread = known_projects()
        for j in projects:
            name = (((j.get("notify") or {}).get("slack") or {}).get("destination"))
            if name:
                used.add(name)
    except Exception:
        return []
    out = []
    for name in sorted(dests):
        if name not in used:
            out.append(f"WARN: Slack destination '{name}' in {where} is named by no repo TEMPO knows, so nothing is sent to it. "
                       f"To use it, add to the repo's .tempo/config.yaml: notify: {{slack: {{destination: {name}}}}}")
        dest = dests[name] or {}
        tail = "still reach Slack without it" if dest.get("job_mode") else "send nothing to it"
        for key, src in sorted((dest.get("sources") or {}).items()):
            if str(src).startswith("envref:") and dest.get("enabled") is True:
                out.append(f"WARN: Slack destination '{name}': {key.split('.')[-1]} comes from ${{env:{src[7:]}}}, which the scheduled job does not have: "
                           f"reminders and digests {tail}; put it in {where}")
    if unread and any("is named by no repo" in x for x in out):
        out.append(f"WARN: the notify settings of {len(unread)} repo(s) TEMPO knows could not be read ({', '.join(unread)}): "
                   f"a destination listed above may be named there; tempo_config.py --repo {unread[0]} check says why")
    return out


def settings_notes(s, printed=()):
    """The `warnings` of `notify-settings` for this repo (a mistyped destination, a TEMPO_SLACK_* variable that is no longer read),
    as it gives them, `WARN: ` first, none already printed."""
    out = []
    for w in s.get("notes") or []:
        line = w if w.startswith("WARN:") else f"WARN: {w}"
        if line not in printed and line not in out:
            out.append(line)
    return out


def tick_minutes(s):
    try:
        v = int(s["notify"].get("tick_minutes") or 5)
        return v if v > 0 else 5
    except (TypeError, ValueError):
        return 5


def job_env():
    """The environment baked into a job: never a secret."""
    uv = shutil.which("uv")
    parts = []
    here = [x for x in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(x)]  # a stub or tool folder on PATH stays
    for p in here[:1] + ([os.path.dirname(uv)] if uv else []) + [os.path.dirname(sys.executable)] + here[1:] + ["/usr/local/bin", "/usr/bin", "/bin"]:
        if p and p not in parts:
            parts.append(p)
    env = {"PATH": os.pathsep.join(parts), "HOME": str(Path.home())}
    for k in BAKED_ENV:
        if os.environ.get(k):
            env[k] = os.environ[k]
    for k in SECRET_VARS:
        env.pop(k, None)
    return env


def interpreter_problem():
    """None when the job can run: uv is on PATH, or a python that runs tempo_config.py has pyyaml and jsonschema."""
    how = tempo_procs.config_python()
    # the interpreter this run was first started with does not count: the job does not know it
    if how[0] == "uv" or how[0] != tempo_python.first and tempo_procs.has_packages(how[0]):
        return None
    return (f"cannot install: neither uv nor pyyaml and jsonschema for {sys.executable} were found: "
            f"install uv (https://docs.astral.sh/uv/) or run `{sys.executable} -m pip install pyyaml jsonschema`")


def shim_text():
    return SHIM % {"script": repr(SCRIPT), "python": repr(sys.executable)}


def host():
    return sys.platform


def python_exe():
    return sys.executable


def tick_command():
    """`<python> <tempo_notify.py> tick` to schedule by hand: absolute paths, quoted (only when needed) for this host's shell."""
    words = [python_exe(), SCRIPT, "tick"]
    if host().startswith("win"):
        return subprocess.list2cmdline(words)  # double quotes around a part with a space; backslashes stay as they are
    return " ".join(shlex.quote(x) for x in words)


def pick_scheduler(given):
    if given:
        return given
    if host() == "darwin":
        return "launchd"
    if host().startswith("linux"):
        return "systemd" if run(["systemctl", "--user", "show-environment"]).returncode == 0 else "cron"
    return None


def candidates(given):
    if given:
        return [given]
    if host() == "darwin":
        return ["launchd", "cron"]  # `install --scheduler cron` works here too: look for every job that can exist
    if host().startswith("linux"):
        return ["systemd", "cron"]
    return []


# ---------------------------------------------------------------- the three schedulers

def launchd_plist(label, minutes):
    return {"Label": label, "ProgramArguments": [sys.executable, str(shim_path())], "StartInterval": minutes * 60,
            "RunAtLoad": True, "EnvironmentVariables": job_env(),
            "StandardOutPath": str(ndir() / "launchd.out.log"), "StandardErrorPath": str(ndir() / "launchd.err.log")}


def systemd_quote(v):
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'


def linux_env():
    """The env of a systemd unit and of the cron line: job_env() plus the session bus, so notify-send reaches the desktop."""
    env = dict(job_env())
    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{os.getuid()}/bus"
    return env


def systemd_units(minutes):
    env = linux_env()
    lines = "\n".join(f"Environment={systemd_quote(f'{k}={v}')}" for k, v in env.items())
    svc = (f"[Unit]\nDescription=TEMPO notifier tick\n\n[Service]\nType=oneshot\n{lines}\n"
           f"ExecStart={shlex.quote(sys.executable)} {shlex.quote(str(shim_path()))}\n")
    tim = (f"[Unit]\nDescription=TEMPO notifier tick every {minutes} min\n\n[Timer]\nOnBootSec=1min\n"
           f"OnUnitActiveSec={minutes}min\nUnit={UNIT}.service\n\n[Install]\nWantedBy=timers.target\n")
    return svc, tim


CRON_EVERY = (1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30, 60, 120, 180, 240, 360, 480, 720, 1440)


def cron_when(minutes):
    """The five time fields for an interval cron expresses exactly, else None."""
    if minutes not in CRON_EVERY:
        return None
    if minutes == 1440:
        return "0 0 * * *"
    return f"*/{minutes} * * * *" if minutes < 60 else f"0 */{minutes // 60} * * *"


def cron_line(minutes):
    when = cron_when(minutes)
    env = " ".join(f"{k}={shlex.quote(v)}" for k, v in linux_env().items())
    return f"{when} env {env} {shlex.quote(sys.executable)} {shlex.quote(str(shim_path()))} {CRON_MARK}"


def read_crontab():
    """(lines, error). A user with no crontab yet is ([], None); any other failure is an error, never an empty crontab."""
    r = run(["crontab", "-l"])
    if r.returncode == 0:
        return r.stdout.splitlines(), None
    if r.returncode == 1 and "no crontab" in (r.stderr or "").lower():
        return [], None
    return [], f"crontab -l failed (exit {r.returncode}): {(r.stderr or r.stdout).strip()[:200] or 'no output'}"


def write_crontab(lines):
    return run(["crontab", "-"], input="".join(x + "\n" for x in lines))


def is_ours(line):
    return line.rstrip().endswith(CRON_MARK)


# ---------------------------------------------------------------- commands

def write(path, text, mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mode:
        path.chmod(mode)


def cmd_install(a):
    sched = pick_scheduler(a.scheduler)
    existing = None
    if sched == "cron":
        existing, err = read_crontab()
        if err:
            print(f"cannot install: {err}; your crontab was left alone")
            return 1
    minutes_arg = a.every
    if minutes_arg is not None and minutes_arg < 1:
        print("--every must be at least 1")
        return 1
    if sched is None:
        n = minutes_arg if minutes_arg is not None else tick_minutes(settings())
        print(f"no supported scheduler here: run {tick_command()} every {n} minutes with your system's scheduler")
        return 1
    problem = interpreter_problem()
    if problem:
        print(problem)
        return 1
    s = settings()
    minutes = minutes_arg if minutes_arg is not None else tick_minutes(s)
    if sched == "cron" and cron_when(minutes) is None:
        print(f"cron cannot tick every {minutes} min exactly; use one of {' '.join(map(str, CRON_EVERY))}")
        return 1
    if s["error"]:
        say(f"WARN: notify settings could not be read ({s['error']}): the job is installed with the defaults")
    for w in warnings(s) + settings_notes(s, warnings(s)) + destination_warnings():
        say(w)
    uid = os.getuid()
    dry = a.dry_run
    shim = shim_text()
    say(f"{'would write' if dry else 'writing'} {shim_path()}")
    if dry:
        say(shim)
    else:
        write(shim_path(), shim, 0o755)
    if sched == "launchd":
        plist = plist_path(a.label)
        data = plistlib.dumps(launchd_plist(a.label, minutes)).decode("utf-8")
        say(f"{'would write' if dry else 'writing'} {plist}")
        if dry:
            say(data)
            say(f"would run: launchctl bootout gui/{uid}/{a.label}")
            say(f"would run: launchctl bootstrap gui/{uid} {plist}")
            return 0
        write(plist, data)
        ndir().mkdir(parents=True, exist_ok=True)
        run(["launchctl", "bootout", f"gui/{uid}/{a.label}"])
        r = run(["launchctl", "bootstrap", f"gui/{uid}", str(plist)])
        if r.returncode != 0:
            print(f"launchctl bootstrap failed: {(r.stderr or r.stdout).strip()[:300]}")
            return 1
        say(f"installed {a.label}: tick every {minutes} min ({plist})")
        return 0
    if sched == "systemd":
        svc, tim = systemd_units(minutes)
        sp, tp = unit_dir() / f"{UNIT}.service", unit_dir() / f"{UNIT}.timer"
        for p, t in ((sp, svc), (tp, tim)):
            say(f"{'would write' if dry else 'writing'} {p}")
            if dry:
                say(t)
        cmds = [["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", f"{UNIT}.timer"]]
        if dry:
            for c in cmds:
                say("would run: " + " ".join(c))
        else:
            write(sp, svc)
            write(tp, tim)
            for c in cmds:
                r = run(c)
                if r.returncode != 0:
                    print(f"{' '.join(c)} failed: {(r.stderr or r.stdout).strip()[:300]}")
                    return 1
            say(f"installed {UNIT}.timer: tick every {minutes} min")
        say(f'run "loginctl enable-linger {os.environ.get("USER") or "$USER"}" so reminders run while you are logged out')
        return 0
    line = cron_line(minutes)
    say(f"{'would add' if dry else 'adding'} this line to your crontab:")
    say(line)
    if dry:
        return 0
    keep = [x for x in existing if not is_ours(x)]
    r = write_crontab(keep + [line])
    if r.returncode != 0:
        print(f"crontab write failed: {(r.stderr or r.stdout).strip()[:300]}")
        return 1
    say(f"installed the crontab line: tick every {minutes} min")
    return 0


def shim_users():
    """What still runs the shim: launchd labels, the systemd user timer, the cron line. A crontab read error counts as none."""
    out = []
    shim = str(shim_path())
    try:
        for f in sorted((Path.home() / "Library" / "LaunchAgents").glob("*.plist")):
            try:
                if shim in f.read_text(encoding="utf-8", errors="ignore"):
                    out.append(f.stem)
            except OSError:
                pass
    except OSError:
        pass
    if (unit_dir() / f"{UNIT}.timer").exists():
        out.append("systemd user timer")
    if any(is_ours(x) for x in read_crontab()[0]):
        out.append("cron")
    return out


def cmd_uninstall(a):
    did = []
    failed = False
    for sched in candidates(a.scheduler):
        if sched == "launchd":
            plist = plist_path(a.label)
            run(["launchctl", "bootout", f"gui/{os.getuid()}/{a.label}"])
            if plist.exists():
                plist.unlink()
                did.append(f"removed {plist}")
        elif sched == "systemd":
            sp, tp = unit_dir() / f"{UNIT}.service", unit_dir() / f"{UNIT}.timer"
            if sp.exists() or tp.exists():
                run(["systemctl", "--user", "disable", "--now", f"{UNIT}.timer"])
                for p in (sp, tp):
                    if p.exists():
                        p.unlink()
                        did.append(f"removed {p}")
                run(["systemctl", "--user", "daemon-reload"])
        else:
            lines, err = read_crontab()
            if err and not a.scheduler and NO_CRONTAB_CMD in err:
                continue  # no `crontab` command on this host: nothing of ours to remove
            if err:
                say(f"cannot change the crontab: {err}; it was left alone")
                failed = True
                continue
            keep = [x for x in lines if not is_ours(x)]
            if len(keep) != len(lines):
                r = write_crontab(keep)
                if r.returncode != 0:
                    say(f"cannot change the crontab: crontab - failed (exit {r.returncode}): "
                        f"{(r.stderr or r.stdout).strip()[:200] or 'no output'}; it was left alone")
                    failed = True
                    continue
                did.append("removed the crontab line")
    sh = shim_path()
    if sh.exists() and not failed:
        users = shim_users()
        if users:
            did.append(f"kept {sh}: still run by {', '.join(users)}")
        else:
            sh.unlink()
            did.append(f"removed {sh}")
    for d in did:
        say(d)
    if not did and not failed:
        say("nothing to uninstall")
    return 1 if failed else 0


def last_tick():
    try:
        for line in reversed((ndir() / "tick.log").read_text(encoding="utf-8").splitlines()):
            if " tick: " in line:
                return line.split(" tick: ")[0].strip()
    except OSError:
        pass
    return "never"


def cmd_status(a):
    found = []
    for sched in candidates(None):
        if sched == "launchd" and plist_path(a.label).exists():
            loaded = run(["launchctl", "print", f"gui/{os.getuid()}/{a.label}"]).returncode == 0
            found.append(f"launchd ({a.label}{'' if loaded else ', not loaded'})")
        elif sched == "systemd" and (unit_dir() / f"{UNIT}.timer").exists():
            found.append(f"systemd user timer ({UNIT}.timer)")
        elif sched == "cron" and any(is_ours(x) for x in read_crontab()[0]):
            found.append("cron")
    say(f"installed: {'yes' if found else 'no'}")
    say(f"scheduler: {', '.join(found) or 'none'}")
    say(f"last tick: {last_tick()}")
    s = settings()
    for w in warnings(s) + settings_notes(s, warnings(s)) + destination_warnings():
        say(w)
    try:
        import tempo_notify
        for line in tempo_notify.failed_cancels():
            say(line)
    except Exception as e:  # a status never fails on the receipts it cannot read
        say(f"WARN: could not read the receipts: {type(e).__name__}")
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="tempo_notify.py", description="TEMPO notifier scheduler", allow_abbrev=False)
    sp = p.add_subparsers(dest="cmd", required=True)
    x = sp.add_parser("install", allow_abbrev=False)
    x.add_argument("--every", type=int, metavar="MIN")
    x.add_argument("--dry-run", action="store_true")
    y = sp.add_parser("uninstall", allow_abbrev=False)
    z = sp.add_parser("status", allow_abbrev=False)
    for q in (x, y, z):
        q.add_argument("--label", default=LABEL)
    for q in (x, y):
        q.add_argument("--scheduler", choices=SCHEDULERS)
    a = p.parse_args(argv)
    try:
        return {"install": cmd_install, "uninstall": cmd_uninstall, "status": cmd_status}[a.cmd](a)
    except OSError as e:
        print(f"tempo_notify: {a.cmd}: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
