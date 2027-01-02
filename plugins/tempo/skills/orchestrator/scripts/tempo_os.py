"""The few calls that differ between POSIX (macOS, Linux) and native Windows. Standard library only.

POSIX keeps the calls the scripts always used. Windows has no fcntl, killpg, process groups, /proc or ps,
and os.kill(pid, 0) there terminates the process instead of probing it, so nothing outside this module
calls os.kill, os.killpg or fcntl.
"""
import contextlib
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time

WINDOWS = os.name == "nt"

if WINDOWS:
    import ctypes
    import msvcrt
    for _s in (sys.stdin, sys.stdout, sys.stderr):  # the console code page cannot carry every character a task holds
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
else:
    import fcntl

# Windows locks are mandatory byte ranges: lock one byte far past the text a slot file holds, so other
# processes can still read who holds it.
_LOCK_AT = 1 << 30


def lock(f, block=True):
    """Exclusive lock on open file `f`, released when it closes. Raises OSError when `block` is False and it is held."""
    if not WINDOWS:
        fcntl.flock(f, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        return
    f.flush()
    while True:
        os.lseek(f.fileno(), _LOCK_AT, os.SEEK_SET)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            if not block:
                raise
            time.sleep(0.05)  # LK_LOCK gives up after 10 s; the state lock must wait as long as it takes


def alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if not WINDOWS:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() == 5  # access denied: it exists, it is another user's
    code = ctypes.c_ulong()
    ok = k32.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k32.CloseHandle(ctypes.c_void_p(h))
    return bool(ok) and code.value == 259  # STILL_ACTIVE


def kill(pid, force=False, group=False):
    """SIGTERM (or SIGKILL with `force`) to `pid`, or to its process group with `group`. Never raises.
    Windows: taskkill /T /F, always the whole tree. It has no process groups, and a console program ignores
    the polite taskkill, so the grace period would only be lost time. A process `spawn` started also has its job
    killed: Git Bash's fork and exec leave children whose parent PID is gone, which taskkill /T misses."""
    try:
        if WINDOWS:
            # Open the job first: its name dies with the process that holds it. Kill the tree before the job, while
            # its parent links hold: an app-execution-alias program (a Store or install-manager python.exe) starts
            # outside the job.
            job = _job(pid)
            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True, timeout=30)
            if job:
                _k32().TerminateJobObject(job, 1)
                _k32().CloseHandle(job)
        else:
            (os.killpg if group else os.kill)(int(pid), signal.SIGKILL if force else signal.SIGTERM)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass


def spawn(args, **kw):
    """Popen in its own session (POSIX) or process group, without a console (Windows), so it outlives the caller."""
    if not WINDOWS:
        return subprocess.Popen(args, start_new_session=True, **kw)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW | 0x4  # CREATE_SUSPENDED
    try:  # out of the caller's job object, which may kill everything in it when the Bash tool call ends
        proc = subprocess.Popen(args, creationflags=flags | 0x01000000, **kw)  # CREATE_BREAKAWAY_FROM_JOB
    except OSError:  # the job forbids breakaway
        proc = subprocess.Popen(args, creationflags=flags, **kw)
    # Its own named job, joined before it runs: every descendant inherits it, so kill() finds them all.
    # A job's name lives only while a handle to it is open, so the process holds a copy of the handle.
    child = ctypes.c_void_p(int(proc._handle))
    try:
        k32 = _k32()
        job = ctypes.c_void_p(k32.CreateJobObjectW(None, _job_name(proc.pid, _created(handle=child))))
        if job.value:
            k32.AssignProcessToJobObject(job, child)
            k32.DuplicateHandle(ctypes.c_void_p(k32.GetCurrentProcess()), job, child,
                                ctypes.byref(ctypes.c_void_p()), 0, False, 0x2)  # DUPLICATE_SAME_ACCESS
            k32.CloseHandle(job)
    finally:  # a failed job setup costs the job, never leaves the process suspended
        ctypes.WinDLL("ntdll").NtResumeProcess(child)
    return proc


def lower_priority(nice):
    """Lower this process's CPU priority by `nice` (1 to 19; 0: leave it). What it starts afterwards inherits it. Windows
    has classes, not steps: any value means "below normal". Never fails a run."""
    if not nice:
        return
    try:
        if WINDOWS:
            k32 = _k32()
            k32.SetPriorityClass(ctypes.c_void_p(k32.GetCurrentProcess()), 0x4000)  # BELOW_NORMAL_PRIORITY_CLASS
        else:
            os.nice(int(nice))
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def _k32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = k32.OpenJobObjectW.restype = k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.OpenProcess.restype = ctypes.c_void_p
    return k32


def _job_name(pid, created):
    """Named by PID and creation time: a later process that reuses the PID never reaches the old job."""
    return f"Local\\tempo-{pid}-{created}"


def _created(pid=None, handle=None):
    """Creation time (FILETIME ticks) of a live process, from its handle or its PID; None when gone or unreadable."""
    k32 = _k32()
    h = handle if handle is not None else k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        t = [ctypes.c_ulonglong() for _ in range(4)]  # creation, exit, kernel, user
        return t[0].value if k32.GetProcessTimes(ctypes.c_void_p(getattr(h, "value", h)), *map(ctypes.byref, t)) else None
    finally:
        if handle is None:
            k32.CloseHandle(ctypes.c_void_p(h))


def start_ticks(proc):
    """Windows: creation time of Popen `proc` as tempo_procs' process table gives it (0.1 us ticks since year 1,
    UTC); None elsewhere or when it cannot be read."""
    if not WINDOWS:
        return None
    try:
        t = _created(handle=ctypes.c_void_p(int(proc._handle)))
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    # FILETIME counts 100 ns from 1601; the table's CreationDate holds whole microseconds: floor to match it
    return (t + 504911232000000000) // 10 * 10 if t else None


def _job(pid, access=0x0008):  # JOB_OBJECT_TERMINATE
    created = _created(int(pid))
    h = _k32().OpenJobObjectW(access, False, _job_name(int(pid), created)) if created else None
    return ctypes.c_void_p(h) if h else None


def hold_job(pid):
    """Windows: a handle on the job of a process `spawn` started, which keeps the job's name and members reachable
    after that process exits (job_pids, close_job). None elsewhere, or when the process is already gone."""
    if not WINDOWS:
        return None
    try:
        return _job(pid, 0x000C)  # JOB_OBJECT_QUERY | JOB_OBJECT_TERMINATE
    except (OSError, ValueError):
        return None


def job_pids(job):
    """PIDs of the processes still in `job` (from hold_job); [] when there is none or it cannot be read."""
    if not (WINDOWS and job):
        return []

    class Ids(ctypes.Structure):  # JOBOBJECT_BASIC_PROCESS_ID_LIST
        _fields_ = [("assigned", ctypes.c_ulong), ("listed", ctypes.c_ulong), ("ids", ctypes.c_size_t * 4096)]
    ids = Ids()
    if not _k32().QueryInformationJobObject(job, 3, ctypes.byref(ids), ctypes.sizeof(ids), None):
        return []
    return [int(ids.ids[i]) for i in range(min(ids.listed, 4096))]


def close_job(job):
    """Let go of a hold_job handle. The processes in the job keep running."""
    if WINDOWS and job:
        try:
            _k32().CloseHandle(job)
        except OSError:
            pass


def shell(cmd):
    """argv that runs a command line through bash. On Windows that is Git Bash: a bare `bash` there can be the
    WSL launcher in System32, which runs the command in Linux, not in this checkout."""
    return [git_bash() or "bash", "-c", cmd]


def split(line):
    """The words of a command line given as one argument (`--cfg "uv run --quiet <path>"`). On Windows a Git Bash path
    (`/c/Users/x`) becomes `C:/Users/x`: a program started without bash does not know the first form (#174)."""
    words = shlex.split(line)
    return [re.sub(r"^/([A-Za-z])/", lambda m: m[1].upper() + ":/", w) for w in words] if WINDOWS else words


# words a shell takes as they are: names of commands, subcommands and flags
_PLAIN_WORD = re.compile(r"-{0,2}[A-Za-z][A-Za-z-]*")


def command_lines(words):
    """[(shell, line)]: the command `words` as a person can paste it, for a POSIX shell, or on Windows for PowerShell
    and for cmd.exe."""
    if not WINDOWS:
        return [("POSIX", shlex.join(words))]

    def powershell(word):  # in single quotes nothing expands; it takes the typographic ones for quotes too
        if _PLAIN_WORD.fullmatch(word):
            return word
        return "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", word) + "'"

    def cmd(word):  # a Windows path holds no double quote
        return word if _PLAIN_WORD.fullmatch(word) else f'"{word}"'

    first = powershell(words[0])
    call = "& " if first != words[0] else ""  # a quoted program is only text without the call operator
    return [("PowerShell", call + " ".join(map(powershell, words))), ("cmd.exe", " ".join(map(cmd, words)))]


def command(cmd):
    """argv for a run's COMMAND: one command line runs through bash, several arguments as a list. On Windows a list
    runs through Git Bash too: CreateProcess finds only a program's .exe, so `flutter`, `pnpm` and `npm` (a .bat or
    .cmd there) fail to start as a list. Without Git Bash the program is resolved on PATH with PATHEXT."""
    if len(cmd) == 1:
        return shell(cmd[0])
    if not WINDOWS:
        return list(cmd)
    if git_bash():
        return shell(shlex.join(cmd))
    return [which(cmd[0]) or cmd[0], *cmd[1:]]


def memory():
    """(total MB, free MB) on Windows, from GlobalMemoryStatusEx; None elsewhere or when it cannot be read.
    Free is what a new process can get without paging (ullAvailPhys)."""
    if not WINDOWS:
        return None
    import ctypes

    class Status(ctypes.Structure):  # MEMORYSTATUSEX
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                    ("avail", ctypes.c_ulonglong), ("total_page", ctypes.c_ulonglong), ("avail_page", ctypes.c_ulonglong),
                    ("total_virtual", ctypes.c_ulonglong), ("avail_virtual", ctypes.c_ulonglong),
                    ("avail_extended", ctypes.c_ulonglong)]
    st = Status()
    st.length = ctypes.sizeof(Status)
    try:
        if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(st)):
            return None
    except (OSError, AttributeError):
        return None
    return st.total // 2 ** 20, st.avail // 2 ** 20


def git_bash():
    """Git Bash's bash.exe on Windows, else None. git.exe sits in Git\\cmd, Git\\bin or Git\\mingw64\\bin."""
    if not WINDOWS:
        return None
    env = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH")
    if env and os.path.isfile(env):
        return env
    git = which("git")
    d = os.path.dirname(git) if git else None
    for _ in range(3):
        if not d:
            break
        for rel in (("bin", "bash.exe"), ("usr", "bin", "bash.exe")):
            if os.path.isfile(os.path.join(d, *rel)):
                return os.path.join(d, *rel)
        d = os.path.dirname(d)
    bash = which("bash")  # skip System32\bash.exe, the WSL launcher
    return bash if bash and "system32" not in bash.lower() else None


def replace(src, dst):
    """os.replace. Windows refuses it while another process (the dashboard) has `dst` open: retry briefly."""
    for i in range(40):
        try:
            return os.replace(src, dst)
        except PermissionError:
            if not WINDOWS or i == 39:
                raise
            time.sleep(0.05)


def replace_text(path, text):
    """Write `text` to `path` through a temporary file beside it: a reader never sees a half-written one. The temporary
    file is made new, so that nothing put at its name, such as a link to another file, is written through."""
    while True:
        part = path.with_name(f".{path.name}.{int.from_bytes(os.urandom(6), 'big')}.tmp")
        try:
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            break
        except FileExistsError:
            continue
    try:
        with open(fd, "w", encoding="utf-8") as f:
            f.write(text)
        replace(part, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(part)
        raise


class Unreadable(Exception):
    """A file that is there and cannot be read: never the same as one that is gone."""


def read_text(path):
    """The text of UTF-8 file `path`, None when there is none. Any other failure to open it (Windows refuses an open
    while the file is being replaced) is retried for about 2 s, then raises Unreadable."""
    for i in range(40):
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as e:
            if i == 39:
                raise Unreadable(f"cannot read {path}: {e}") from e
            time.sleep(0.05)


def flush(fd):
    """Empty the file's buffers to the disk. On macOS os.fsync leaves the drive's own cache, so F_FULLFSYNC is used
    there, and os.fsync where the file system refuses it."""
    if sys.platform == "darwin":
        try:
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            return
        except OSError:
            pass
    os.fsync(fd)


def uid():
    return os.getuid() if hasattr(os, "getuid") else -1


def inside_cwd(path, avoid=()):
    """Whether `path` is the current directory or a folder of `avoid`, or lies inside one."""
    there = os.path.normcase(os.path.realpath(path))
    for folder in (os.getcwd(), *avoid):
        here = os.path.normcase(os.path.realpath(folder))
        if there == here or there.startswith(os.path.join(here, "")):
            return True
    return False


def on_path(name, avoid=()):
    """`name` in a folder of PATH, else None. Never the current directory (on Windows a checkout there would be
    searched first) or a folder of `avoid`, nor a relative entry or one inside them."""
    names = [name + ext for ext in (".exe", ".cmd", ".bat")] if WINDOWS else [name]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip('"')
        if not entry or not os.path.isabs(entry) or inside_cwd(entry, avoid):
            continue
        for x in names:
            found = os.path.join(entry, x)
            if os.path.isfile(found) and (WINDOWS or os.access(found, os.X_OK)):
                return found
    return None


def which(name):
    """shutil.which, except that on Windows a program in the current directory is never the answer: before Python
    3.12 shutil.which looks there first, whatever the environment says."""
    hit = shutil.which(name)
    if WINDOWS and hit and (not os.path.isabs(hit) or inside_cwd(hit)):
        return on_path(name)
    return hit


def prepare_env():
    """Call first in main(): what this process and everything it starts inherit."""
    if WINDOWS:  # CreateProcess then skips the current directory for a bare program name
        os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    # `uv tool run python` runs a script from a throwaway environment in uv's cache: it is first on PATH, ahead of
    # one you activated, and `uv cache prune` removes it. Neither a worker nor a printed command is to name it.
    own = os.path.realpath(sys.prefix)
    if sys.prefix != sys.base_prefix and os.path.basename(os.path.dirname(own)).startswith("archive-"):
        theirs = os.path.normcase(os.path.realpath(os.path.dirname(sys.executable)))
        os.environ["PATH"] = os.pathsep.join(x for x in os.environ.get("PATH", "").split(os.pathsep)
                                             if not x or os.path.normcase(os.path.realpath(x)) != theirs)
        sys.executable = os.path.realpath(getattr(sys, "_base_executable", None) or sys.executable)
