"""Run a TEMPO script's `main(argv)` in-process with isolated env, cwd, stdout/stderr, and optional patches."""
import contextlib
import io
import os
import sys
import types
import warnings
from unittest import mock


def run_main(main_fn, argv, env=None, cwd=None, patches=(), use_sys_argv=False):
    """Execute `main_fn(list(argv))` in-process and return SimpleNamespace(returncode, stdout, stderr)."""
    buf_out, buf_err = io.StringIO(), io.StringIO()
    rc = 0
    old_cwd = os.getcwd()
    str_argv = [str(a) for a in argv]
    with contextlib.ExitStack() as stack:
        # a script run as its own process does not print ResourceWarning; under unittest a supervisor it spawns and leaves
        # running would put one in the captured stderr
        stack.enter_context(warnings.catch_warnings())
        warnings.filterwarnings("ignore", r"subprocess \d+ is still running", ResourceWarning)
        if env is not None:
            stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
        if use_sys_argv:
            stack.enter_context(mock.patch.object(sys, "argv", ["script", *str_argv]))
        for target, attr, value in patches:
            stack.enter_context(mock.patch.object(target, attr, value))
        stack.enter_context(contextlib.redirect_stdout(buf_out))
        stack.enter_context(contextlib.redirect_stderr(buf_err))
        if cwd is not None:
            os.chdir(cwd)
        try:
            res = main_fn() if use_sys_argv else main_fn(str_argv)
            rc = 0 if res is None else int(res)
        except SystemExit as ex:
            if ex.code is None or ex.code == 0:
                rc = 0
            elif isinstance(ex.code, int):
                rc = ex.code
            else:
                buf_err.write(str(ex.code) + "\n")
                rc = 1
        finally:
            if cwd is not None:
                os.chdir(old_cwd)
    return types.SimpleNamespace(returncode=rc, stdout=buf_out.getvalue(), stderr=buf_err.getvalue())
