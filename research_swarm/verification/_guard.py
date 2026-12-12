"""Restrictive launcher executed inside the verification sandbox.

Usage: python -S -s -P -B _guard.py CPU_SECONDS FSIZE_MB SCRIPT [ARGS...]

This module is copied into the sandbox workspace and is not imported by the host process. It limits
resources and installs an audit hook that denies network access, process creation, native-code
loading and file access outside the workspace. Inside a container the same hook adds a second layer.
On the host it is best-effort hardening for operator-reviewed or model-written code, not a security
boundary against code written to defeat it.
"""

import os
import resource
import runpy
import sys
import sysconfig

cpu, fsize, script, *rest = sys.argv[1:]
cpu_seconds = int(cpu)
resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))
resource.setrlimit(resource.RLIMIT_FSIZE, (int(fsize) * 1024 * 1024,) * 2)
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
try:
    resource.setrlimit(resource.RLIMIT_NOFILE, (96, 96))
except (ValueError, OSError):
    pass
if sys.platform.startswith("linux"):
    limit = 1024 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

WORK = os.path.realpath(os.getcwd())
READABLE = {os.path.realpath(p) for p in (
    sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix,
    *sysconfig.get_paths().values(),
    "/dev/null", "/dev/urandom", "/dev/zero", "/usr/share/zoneinfo", "/etc/localtime",
    "/private/etc/localtime", "/usr/lib", "/System", "/Library/Frameworks", "/lib", "/lib64",
)}
DENIED_EVENTS = {
    "socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg", "socket.getaddrinfo",
    "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo", "socket.listen",
    "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty",
    "os.chdir", "os.fchdir", "os.chroot", "os.kill", "os.killpg", "ctypes.dlopen", "ctypes.dlsym",
    "ctypes.cdata", "ctypes.addressof", "ctypes.call_function", "mmap.__new__", "signal.pthread_kill",
    "shutil.chown", "os.setuid", "os.setgid", "os.putenv",
}
DENIED_IMPORTS = {"ctypes", "_ctypes", "multiprocessing", "_posixsubprocess", "pty", "webbrowser"}
WRITE_EVENTS = {
    "os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.truncate", "os.chmod", "os.utime",
    "os.symlink", "os.link", "os.mkfifo", "os.mknod", "shutil.rmtree", "shutil.copyfile", "shutil.move",
}
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def inside(path, roots):
    full = os.path.realpath(os.path.join(WORK, os.fsdecode(path)))
    return any(full == root or full.startswith(root.rstrip("/") + "/") for root in roots)


def refuse(reason):
    try:
        os.write(2, ("SWARM_SANDBOX_VIOLATION " + reason + "\n").encode())
    except OSError:
        pass
    raise PermissionError("sandbox: " + reason)


def hook(event, args):
    if event == "open":
        path, _mode, flags = args
        if isinstance(path, int):
            return
        writing = isinstance(flags, int) and flags & WRITE_FLAGS
        if writing and not inside(path, {WORK}):
            refuse("write outside the workspace: " + os.fsdecode(path)[:80])
        if not writing and not inside(path, {WORK, *READABLE}):
            refuse("read outside the workspace: " + os.fsdecode(path)[:80])
    elif event in DENIED_EVENTS or event.startswith("os.exec") or event.startswith("os.spawn"):
        refuse(event)
    elif event == "import" and args[0].split(".")[0] in DENIED_IMPORTS:
        refuse("import " + args[0])
    elif event in WRITE_EVENTS:
        for value in args:
            if isinstance(value, (str, bytes, os.PathLike)) and not inside(value, {WORK}):
                refuse(event + " outside the workspace")
    elif event in ("os.listdir", "os.scandir") and args and isinstance(args[0], (str, bytes, os.PathLike)):
        if not inside(args[0], {WORK, *READABLE}):
            refuse("listing outside the workspace")


sys.addaudithook(hook)
sys.argv = [script, *rest]
sys.path.append(WORK)
runpy.run_path(script, run_name="__main__")
