#!/usr/bin/env python3
"""TEMPO notifier scheduler: runs `tempo_notify.py tick` every few minutes without a Claude session. Standard library only.

Reached as `tempo_notify.py install|uninstall|status`; this module holds the code.

Usage: tempo_notify.py <command> [args]
  install   [--label L] [--every MIN] [--scheduler launchd|systemd|cron|schtasks] [--dry-run]
                                        write the shim and the job (macOS launchd; Linux systemd user timer or cron; Windows
                                        Task Scheduler, for this user, no administrator), then test it from the job itself:
                                        JOB: OK, or a WARN for `gh` or a ticket tool it cannot use;
                                        --every defaults to notify.tick_minutes (5); cron takes only an interval it expresses exactly
                                        (1 2 3 4 5 6 10 12 15 20 30 60 120 180 240 360 480 720 1440); --dry-run prints and changes nothing
  uninstall [--label L] [--scheduler launchd|systemd|cron|schtasks]
                                        remove the job and the shim
  status    [--label L]                 installed or not, the scheduler, the last tick time, a WARN for each secret the job
                                        cannot see, and every receipt that could not be cancelled
--label names the launchd job and the Windows task (default tempo.notify); the systemd units are tempo-notify.service/.timer and the cron line
ends `# tempo-notify`. Without --scheduler: darwin uses launchd; Linux uses a systemd user timer when `systemctl --user`
answers, else cron; Windows uses schtasks; anywhere else `install` refuses, writes nothing and prints `<python> <tempo_notify.py> tick` to schedule by hand.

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
import time
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":  # on a fixed Python, before anything else
    import tempo_python  # noqa: E402
    tempo_python.switch(required=not tempo_python.helps())
import tempo_notify_channels as channels  # noqa: E402
import tempo_procs  # noqa: E402

LABEL = "tempo.notify"
UNIT = "tempo-notify"
CRON_MARK = "# tempo-notify"
SCHEDULERS = ("launchd", "systemd", "cron", "schtasks")
PROBE, PROBED = "probe.request", "probe.json"  # in the notify folder: the install asks, the next tick of the job answers
PROBE_WAIT = 90  # seconds
BAKED_ENV = ("TEMPO_CACHE", "TEMPO_MACHINE_FILE", "TEMPO_LOCK_DIR", "TEMPO_CHECKOUT_STORE", "XDG_CONFIG_HOME",
             "TEMPO_NOTIFY_FILE", "TEMPO_PUSHOVER_API", "TEMPO_SLACK_API", "TEMPO_NOTIFY_NOW", "TEMPO_LAND")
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

ENV = %(env)s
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
            quiet = {} if sys.stdout else {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}  # pythonw has none
            return subprocess.call([python, script, "tick"], stdin=subprocess.DEVNULL, env={**os.environ, **ENV},
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **quiet)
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
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, **kw)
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
    for p in here[:1] + ([os.path.dirname(uv)] if uv else []) + [os.path.dirname(sys.executable)] + here[1:] + ([] if host().startswith("win") else ["/usr/local/bin", "/usr/bin", "/bin"]):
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
    """None when the job can run: in its environment uv is on PATH, or a python that runs tempo_config.py has pyyaml
    and jsonschema."""
    env = job_env()
    how = tempo_procs.config_python(env)
    if how[0] == "uv" or tempo_procs.has_packages(how[0], env):
        return None
    return (f"cannot install: neither uv nor pyyaml and jsonschema for {sys.executable} were found: "
            f"install uv (https://docs.astral.sh/uv/) or run `{sys.executable} -m pip install pyyaml jsonschema`")


def shim_text():
    """The Windows task gives a process no environment of its own, so there the shim holds the job's."""
    env = {k: v for k, v in job_env().items() if k != "HOME"} if host().startswith("win") else {}
    return SHIM % {"script": repr(SCRIPT), "python": repr(sys.executable), "env": repr(env)}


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
    return "schtasks" if host().startswith("win") else None


def candidates(given):
    if given:
        return [given]
    if host() == "darwin":
        return ["launchd", "cron"]  # `install --scheduler cron` works here too: look for every job that can exist
    if host().startswith("linux"):
        return ["systemd", "cron"]
    return ["schtasks"] if host().startswith("win") else []


# ---------------------------------------------------------------- the four schedulers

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


def windowless_python():
    """pythonw.exe beside this interpreter, so that no console window opens at each tick."""
    w = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return w if os.path.exists(w) else sys.executable


def task_xml(minutes):
    """The Task Scheduler definition: this user's own task while logged on, on battery too, never two at once."""
    user = "\\".join(x for x in (os.environ.get("USERDOMAIN"), os.environ.get("USERNAME")) if x)
    who = f"<UserId>{escape(user)}</UserId>" if user else ""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>TEMPO notifier tick</Description></RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <Repetition><Interval>PT{minutes}M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <StartBoundary>2024-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">{who}<LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT30M</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{escape(windowless_python())}</Command><Arguments>{escape(subprocess.list2cmdline([str(shim_path())]))}</Arguments></Exec>
  </Actions>
</Task>
"""


def task_exists(label):
    return run(["schtasks", "/Query", "/TN", label]).returncode == 0


# ---------------------------------------------------------------- the test from the job itself

def ask_probe():
    """Ask the next tick to say what it can reach. Before the job starts: launchd runs it at once."""
    import tempo_notify
    tempo_notify.write_runner()  # the shim runs the script this names
    (ndir() / PROBED).unlink(missing_ok=True)
    nonce = f"{os.getpid()}-{time.time()}"
    write(ndir() / PROBE, nonce)
    return nonce


def answer_probe():
    """For a tick of the job: what it can reach, when an install asked."""
    try:
        nonce = (ndir() / PROBE).read_text(encoding="utf-8")
    except OSError:
        return
    r = run([sys.executable, os.path.join(os.path.dirname(SCRIPT), "tempo_land.py"), "probe"], timeout=PROBE_WAIT)
    try:
        said = json.loads(r.stdout)
    except ValueError:
        said = {"gh": (r.stderr.strip().splitlines() or ["the test gave no answer"])[-1], "tickets": {}}
    import tempo_notify
    tempo_notify.write_json(ndir() / PROBED, {**said, "nonce": nonce})
    tempo_notify.write_json(ndir() / "land.json", {"at": time.time(), "gh": said["gh"]})
    (ndir() / PROBE).unlink(missing_ok=True)


def start_job(sched, label):
    """Run the job now, as its scheduler does. cron cannot, so its own line's environment is used."""
    if sched == "launchd":
        return run(["launchctl", "kickstart", f"gui/{os.getuid()}/{label}"])
    if sched == "systemd":
        return run(["systemctl", "--user", "start", "--no-block", f"{UNIT}.service"])
    if sched == "schtasks":
        return run(["schtasks", "/Run", "/TN", label])
    return run([sys.executable, str(shim_path())], timeout=PROBE_WAIT, env=linux_env())


def show_probe(sched, label, nonce):
    """Start the job and print what it could reach."""
    r = start_job(sched, label)
    end, said = time.monotonic() + (0 if r.returncode else PROBE_WAIT), None
    while said is None:
        try:
            got = json.loads((ndir() / PROBED).read_text(encoding="utf-8"))
            said = got if got.get("nonce") == nonce else None
        except (OSError, ValueError):
            pass
        if said is None:
            if time.monotonic() >= end:
                break
            time.sleep(0.5)
    if said is None:
        why = (r.stderr or r.stdout).strip()[:200] if r.returncode else f"no answer in {PROBE_WAIT} s"
        say(f"WARN: the job could not be tested ({why or 'it did not start'}). Look at `status`; until its last tick shows a "
            f"time, run /tempo:cleanup after a merge")
        return
    if said["gh"] == "ok":
        say("JOB: OK gh works from the job")
    else:
        say(f"WARN: gh does not work from the job ({said['gh']}): it sees no merge, so run /tempo:cleanup after each one. "
            f"A login kept in a shell variable is not there; `gh auth login` stores one the job can use")
    for repo, got in sorted((said.get("tickets") or {}).items()):
        say(f"JOB: OK the ticket tool works from the job for {repo}" if got.startswith("ok") else
            f"WARN: the ticket tool does not work from the job for {repo} ({got}): its tickets do not move at the merge; "
            f"run /tempo:cleanup there")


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
    uid = os.getuid() if hasattr(os, "getuid") else None
    dry = a.dry_run
    shim = shim_text()
    say(f"{'would write' if dry else 'writing'} {shim_path()}")
    if dry:
        say(shim)
    else:
        write(shim_path(), shim, 0o755)
        nonce = ask_probe()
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
        show_probe(sched, a.label, nonce)
        return 0
    if sched == "schtasks":
        xml = task_xml(minutes)
        path = ndir() / "task.xml"
        cmd = ["schtasks", "/Create", "/TN", a.label, "/XML", str(path), "/F"]
        say(f"{'would write' if dry else 'writing'} {path}")
        if dry:
            say(xml)
            say("would run: " + subprocess.list2cmdline(cmd))
            return 0
        path.write_text(xml, encoding="utf-16")
        r = run(cmd)
        if r.returncode != 0:
            print(f"schtasks /Create failed: {(r.stderr or r.stdout).strip()[:300]}")
            return 1
        say(f"installed the task {a.label}: tick every {minutes} min, while you are logged on")
        show_probe(sched, a.label, nonce)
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
            show_probe(sched, a.label, nonce)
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
    show_probe(sched, a.label, nonce)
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
    if host().startswith("win") and task_exists(LABEL):
        out.append("Windows task")
    return out


def installed():
    """What runs the tick on this machine, whatever its label; [] when nothing does."""
    return shim_users()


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
        elif sched == "schtasks":
            if task_exists(a.label):
                r = run(["schtasks", "/Delete", "/TN", a.label, "/F"])
                if r.returncode != 0:
                    say(f"cannot remove the task {a.label}: {(r.stderr or r.stdout).strip()[:200]}")
                    failed = True
                    continue
                (ndir() / "task.xml").unlink(missing_ok=True)
                did.append(f"removed the task {a.label}")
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
        elif sched == "schtasks" and task_exists(a.label):
            found.append(f"Windows task ({a.label})")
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
