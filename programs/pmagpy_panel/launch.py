"""
One-command launcher for the PmagPy Panel applications.

What it does, for whichever application (or set of them) is passed to it:
* stops a PmagPy application server already listening on the port (so you
  never have to hunt down and kill the old one); a port another program
  listens on is left to it, and the next free port is used instead,
* starts ``panel serve`` in *dev* mode, which reloads the app whenever its
  source changes — after an edit just refresh the browser tab (the hub, which
  serves several applications, leaves it off unless ``--reload``: dev mode
  builds every served application before the server answers),
* waits until the app answers before opening a browser, so the tab is never
  blank while the first dataset is read.

One application on its own is served at ``/<its name>``; several together are
served side by side on one port, with the first of them as the site's index
page, and every application is told where that index is (``PMAGPY_APPS_URL``)
so it can show the way back. That is how the hub runs the family.

Note that Panel's ``--dev`` reload does **not** push an edited ``_esm`` string
to the browser: change one of the components in ``widgets.py`` and the server
must be restarted, or the old JavaScript keeps running.

An application wraps this with its own file, environment prefix and port; see
``programs/pmagpy_directions/launch.py``.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import re
import signal
import socket
import subprocess
import sys
import time
from typing import Sequence, Union
from urllib.parse import quote

from .runtime import HUB_URL_VAR, open_ui


def pids_on_port(port: int) -> list[int]:
    """PIDs listening on a TCP port (Windows via netstat, macOS/Linux via lsof; empty if neither runs)."""
    if sys.platform == "win32":
        return _listening_pids_in_netstat(_netstat(), port)
    try:
        out = subprocess.run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"], capture_output=True, text=True)
    except OSError:
        return []
    return [int(p) for p in out.stdout.split() if p.strip().isdigit()]


def _netstat() -> str:
    """``netstat -ano`` (IPv4 and IPv6 sockets) as text; empty if it cannot run."""
    try:
        # netstat writes in the console's code page, which need not be Python's: never fail on a byte
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, errors="replace")
    except OSError:
        return ""
    return out.stdout


def _listening_pids_in_netstat(text: str, port: int) -> list[int]:
    """The PIDs of the TCP sockets listening on ``port`` in Windows ``netstat -ano`` output.

    A listening socket is told by its foreign address, ``0.0.0.0:0`` or ``[::]:0``,
    not by the state column, which Windows translates ("LISTENING", "ABHÖREN" …)
    sometimes into more than one word: the PID is the last column, whatever is between.
    """
    pids = set()
    for line in text.splitlines():
        # "  TCP    0.0.0.0:5010    0.0.0.0:0    LISTENING    1234" (or [::]:5010 ... [::]:0)
        fields = line.split()
        if (len(fields) >= 4 and fields[0] == "TCP" and fields[1].rsplit(":", 1)[-1] == str(port)
                and fields[2].rsplit(":", 1)[-1] == "0" and fields[-1].isdigit()):
            pids.add(int(fields[-1]))
    return sorted(pids)


def command_line(pid: int) -> str:
    """The command line a process was started with; empty when it cannot be read."""
    if sys.platform == "win32":
        cmd = ["powershell", "-NoProfile", "-Command",
               f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"]
    else:
        cmd = ["ps", "-o", "command=", "-p", str(int(pid))]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    except OSError:
        return ""
    return out.stdout.strip()


def is_app_server(command: str) -> bool:
    """True for the ``panel serve`` of a PmagPy application (``pmagpy_<name>.py``): a server this launcher
    started, or one like it, which a new launch may replace."""
    return bool(re.search(r"\bpanel\b.*\bserve\b", command) and re.search(r"pmagpy_\w+\.py\b", command))


def stop_previous(port: int) -> int:
    """Stop the PmagPy application servers listening on ``port``; returns how many were stopped.

    Only a server :func:`is_app_server` recognises is stopped: anything else listening on the
    port (another program, or a process whose command line cannot be read) is left running.
    """
    pids = [pid for pid in pids_on_port(port) if is_app_server(command_line(pid))]
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    if pids:
        time.sleep(1.5)
    return len(pids)


def free_port(port: int, tries: int = 50) -> int:
    """The first port from ``port`` on that nothing listens on and that can be bound; ``port`` if none is."""
    for candidate in range(port, port + tries):
        if pids_on_port(candidate):
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(("127.0.0.1", candidate))
            except OSError:
                continue
        return candidate
    return port


def _app_name(app_file: str) -> str:
    return os.path.splitext(os.path.basename(app_file))[0]


def _working_dir(app_file: str) -> str:
    """The checkout's root when the application runs from one (pmagpy finds its data files
    relative to the working directory), otherwise wherever the launcher was started."""
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(app_file))))
    return repo if os.path.isfile(os.path.join(repo, "pmagpy", "pmag.py")) else os.getcwd()


def serve_command(app_files: Sequence[str], port: int, dev: bool = True, index: bool = False) -> list[str]:
    """The ``panel serve`` command line for these applications on this port."""
    import socket
    hosts = ["localhost", "127.0.0.1", socket.gethostname(), socket.gethostname().split(".")[0] + ".local"]
    origins = [arg for h in dict.fromkeys(hosts) for arg in ("--allow-websocket-origin", f"{h}:{port}")]
    cmd = [sys.executable, "-m", "panel", "serve", *app_files, "--port", str(port), *origins]
    # each application's assets/ (favicon) at /<app>_assets, so that several on one port do not collide
    assets = [f"{_app_name(f)}_assets={os.path.join(os.path.dirname(os.path.abspath(f)), 'assets')}"
              for f in app_files if os.path.isdir(os.path.join(os.path.dirname(os.path.abspath(f)), "assets"))]
    if assets:
        cmd += ["--static-dirs", *assets]
    if index:
        cmd += ["--index", _app_name(app_files[0])]
    if dev:
        cmd.append("--dev")
    return cmd


def main(app_files: Union[str, Sequence[str]], env_prefix: str, default_port: int, argv=None,
         index: bool = False, reload: bool = True) -> int:
    """Serve the application(s), reading settings from ``<env_prefix>PORT/DIR/OUTPUT``.

    Args:
        app_files: one served file, or several — the first is the one opened in
            the browser and, with `index`, the site's front page.
        env_prefix: the environment prefix the first application answers to; the
            ``--dir`` and ``--output`` options are passed on under it.
        default_port: used unless ``<env_prefix>PORT`` or ``--port`` says otherwise.
        index: serve the first application at ``/`` as well as at its own path,
            and tell the others where it is.
        reload: serve in dev mode unless ``--no-reload`` (``--reload`` turns it on
            when this is False). Panel's dev mode builds every served application
            once before the server answers, so several of them start slowly.
    """
    app_files = [app_files] if isinstance(app_files, str) else list(app_files)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    port_default = os.environ.get(env_prefix + "PORT") or default_port
    ap.add_argument("--port", type=int, default=int(port_default))
    ap.add_argument("--dir", help=f"MagIC directory to open (sets {env_prefix}DIR)")
    ap.add_argument("--output", help=f"the PmagPy folder (default ~/PmagPy): copies of the examples and of studies "
                                     f"that cannot be written in place, and contributions downloaded from MagIC; "
                                     f"every other study is worked on where it is (sets {env_prefix}OUTPUT)")
    ap.add_argument("--no-show", action="store_true", help="do not open a browser tab")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--reload", dest="reload", action="store_true", default=reload,
                       help="reload automatically on code changes (slower start)"
                            + ("; the default" if reload else ""))
    group.add_argument("--no-reload", dest="reload", action="store_false",
                       help="disable automatic reload on code changes" + ("" if reload else "; the default"))
    args = ap.parse_args(argv)

    if importlib.util.find_spec("panel") is None:
        print(f"Panel is not installed for {sys.executable}; install it (pip install panel bokeh) "
              "or run this with the Python that has it", file=sys.stderr)
        return 1

    env = dict(os.environ)
    if args.dir:
        env[env_prefix + "DIR"] = os.path.abspath(os.path.expanduser(args.dir))
    if args.output:
        env[env_prefix + "OUTPUT"] = os.path.abspath(os.path.expanduser(args.output))
    env.setdefault("MPLBACKEND", "Agg")

    n = stop_previous(args.port)
    if n:
        print(f"stopped {n} previous server process(es) on port {args.port}")
    others = pids_on_port(args.port)
    if others:
        port = free_port(args.port + 1)
        what = command_line(others[0]) or f"process {others[0]}"
        print(f"port {args.port} is in use by another program ({what[:120]}); it is left running, "
              f"and this server uses port {port}")
        args.port = port
    root = f"http://localhost:{args.port}/"
    url = root if index else root + _app_name(app_files[0])
    # the folder given is on the page's address too: a tab left open on another study (its address
    # names that one, ?dir=) and reloaded when the server restarts cannot stand in for it
    page = url + (f"?dir={quote(env[env_prefix + 'DIR'])}" if args.dir else "")
    if index:
        env[HUB_URL_VAR] = root

    cmd = serve_command(app_files, args.port, dev=args.reload, index=index)
    print("launching:", " ".join(cmd))
    proc = subprocess.Popen(cmd, env=env, cwd=_working_dir(app_files[0]))
    try:
        # the first page build (reading the dataset) takes several seconds; open the
        # browser only once the app answers, instead of showing a blank tab meanwhile
        print("building the app (the first load reads the dataset; ~10 s) ", end="", flush=True)
        ready = False
        for _ in range(120):
            if proc.poll() is not None:
                break
            try:
                import urllib.request
                with urllib.request.urlopen(url, timeout=5) as resp:
                    ready = resp.status == 200
            except Exception:
                ready = False
            if ready:
                break
            print(".", end="", flush=True)
            time.sleep(1)
        print()
        if ready:
            print(f"ready: {page}   (Ctrl-C here stops the server)")
            if not args.no_show:
                open_ui(page)
        elif proc.poll() is None:
            print(f"the server did not answer at {url}; check the messages above")
        return proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        return 0
