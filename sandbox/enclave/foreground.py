"""Run terminal child processes that handle Ctrl-C themselves."""
import os
import signal
import subprocess
import sys


def can_prompt():
    """A shell background job can have a tty but would receive SIGTTIN on read."""
    try:
        return (sys.stdin.isatty() and sys.stderr.isatty()
                and os.tcgetpgrp(0) == os.getpgrp())
    except OSError:
        return False


def _set_foreground(terminal, group):
    """Allow a background launcher to hand the terminal back to its child."""
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTTOU})
    try:
        os.tcsetpgrp(terminal, group)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def call(command, *, raw_status=False, **kwargs):
    """Wait for cleanup with the child in a separate process group.

    PID and process-group SIGINT have indistinguishable siginfo. Separating the
    groups ensures signals sent to the launcher never also reach the child.
    The child owns the terminal while running, so Ctrl-C reaches it directly.
    This helper runs in the single-threaded launcher.
    """
    blocked = {signal.SIGINT}
    previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, blocked)
    original_preexec = kwargs.pop('preexec_fn', None)
    terminal = None
    process = None
    handoff = False
    launcher_group = os.getpgrp()
    try:
        try:
            terminal = os.open('/dev/tty', os.O_RDONLY | os.O_NOCTTY)
            previous_group = os.tcgetpgrp(terminal)
        except OSError:
            if terminal is not None:
                os.close(terminal)
            terminal = None
        owns_terminal = terminal is not None and previous_group == launcher_group
        new_session = kwargs.get('start_new_session', False)
        handoff = owns_terminal and not new_session

        def prepare_child():
            if not new_session:
                os.setpgid(0, 0)
            if handoff:
                # Transfer before exec: a child reading stdin immediately must
                # not be stopped by SIGTTIN while waiting for the parent.
                _set_foreground(terminal, os.getpgrp())
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
            if original_preexec is not None:
                original_preexec()

        with subprocess.Popen(command, preexec_fn=prepare_child, **kwargs) as process:
            while process.returncode is None:
                pid, status = os.waitpid(process.pid, os.WNOHANG | os.WUNTRACED)
                if pid:
                    if os.WIFSTOPPED(status):
                        # Preserve shell job control when Ctrl-Z stops the child.
                        if terminal is not None and os.tcgetpgrp(terminal) == process.pid:
                            _set_foreground(terminal, launcher_group)
                        os.kill(os.getpid(), signal.SIGSTOP)
                        # fg gives the launcher terminal ownership; bg does not.
                        # Recheck on every resume, including initially background jobs.
                        if (terminal is not None and not new_session
                                and os.tcgetpgrp(terminal) == launcher_group):
                            _set_foreground(terminal, process.pid)
                        os.killpg(process.pid, signal.SIGCONT)
                        continue
                    process.returncode = os.waitstatus_to_exitcode(status)
                    break
                if signal.sigtimedwait(blocked, 0.1) is not None:
                    process.send_signal(signal.SIGINT)
            code = process.returncode
    finally:
        try:
            if terminal is not None:
                try:
                    # Return the terminal only if our child still owns it.
                    # A background completion must not take it from the shell.
                    if ((process is not None and os.tcgetpgrp(terminal) == process.pid)
                            or (process is None and handoff)):
                        _set_foreground(terminal, launcher_group)
                finally:
                    os.close(terminal)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
    return 128 - code if code < 0 and not raw_status else code
