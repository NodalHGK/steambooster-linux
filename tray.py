#!/usr/bin/env python3
"""SteamBooster Linux tray: Перезапустить / Выйти."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("STEAMBOOSTER_ROOT", Path(__file__).resolve().parent))
HOST_PY = ROOT / "host.py"
VENV_PY = ROOT / ".venv" / "bin" / "python"
HOST_PID = ROOT / "host.pid"
TRAY_PID = ROOT / "tray.pid"
HOST_LOG = ROOT / "host.log"
ICON_CANDIDATES = [
    ROOT / "icons" / "steambooster.png",
    ROOT / "packaging" / "icons" / "steambooster.png",
    Path.home() / ".local" / "share" / "icons" / "hicolor" / "128x128" / "apps" / "steambooster.png",
]


def alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def read_pid(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def write_pid(path: Path, pid: int) -> None:
    path.write_text(str(pid) + "\n")


def find_host_pids() -> list[int]:
    pids: list[int] = []
    stored = read_pid(HOST_PID)
    if alive(stored):
        pids.append(stored)  # type: ignore[arg-type]
    patterns = [
        str(HOST_PY),
        f"{VENV_PY} -u host.py",
        f"{VENV_PY} -u {HOST_PY}",
    ]
    for pat in patterns:
        try:
            out = subprocess.check_output(["pgrep", "-f", pat], text=True)
        except subprocess.CalledProcessError:
            continue
        for line in out.split():
            try:
                pid = int(line)
            except ValueError:
                continue
            if alive(pid) and pid not in pids and pid != os.getpid():
                pids.append(pid)
    return pids


def stop_host() -> None:
    for pid in find_host_pids():
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.time() + 3
    while time.time() < deadline and find_host_pids():
        time.sleep(0.1)
    for pid in find_host_pids():
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        HOST_PID.unlink(missing_ok=True)
    except TypeError:
        if HOST_PID.exists():
            HOST_PID.unlink()


def start_host() -> None:
    if find_host_pids():
        return
    if not VENV_PY.is_file() or not HOST_PY.is_file():
        print(f"SteamBooster: нет {VENV_PY} или {HOST_PY}", file=sys.stderr)
        return
    ROOT.mkdir(parents=True, exist_ok=True)
    HOST_LOG.write_text("")
    log_f = open(HOST_LOG, "ab", buffering=0)
    proc = subprocess.Popen(
        ["env", "PYTHONUNBUFFERED=1", str(VENV_PY), "-u", str(HOST_PY)],
        cwd=str(ROOT),
        stdout=log_f,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    write_pid(HOST_PID, proc.pid)


def restart_host(_widget=None) -> None:
    stop_host()
    time.sleep(0.2)
    start_host()


def resolve_icon() -> str:
    for p in ICON_CANDIDATES:
        if p.is_file():
            return str(p)
    return "steam"


def load_indicator():
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    AI = None
    for ns in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(ns, "0.1")
            AI = getattr(__import__("gi.repository", fromlist=[ns]), ns)
            break
        except (ValueError, AttributeError, ImportError):
            continue
    if AI is None:
        raise RuntimeError(
            "Нет AppIndicator. Arch: sudo pacman -S libappindicator python-gobject\n"
            "Debian/Ubuntu: sudo apt install gir1.2-appindicator3-0.1 python3-gi\n"
            "или: sudo apt install gir1.2-ayatanaappindicator3-0.1"
        )
    return AI, Gtk


def quit_app(_widget=None) -> None:
    stop_host()
    try:
        TRAY_PID.unlink(missing_ok=True)
    except TypeError:
        if TRAY_PID.exists():
            TRAY_PID.unlink()
    from gi.repository import Gtk

    Gtk.main_quit()


def already_running_tray() -> bool:
    old = read_pid(TRAY_PID)
    if alive(old) and old != os.getpid():
        return True
    return False


def main() -> int:
    if already_running_tray():
        print(f"SteamBooster tray уже запущен (pid {read_pid(TRAY_PID)})")
        return 0

    try:
        AI, Gtk = load_indicator()
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        # Still keep host if launched without tray deps
        start_host()
        return 1

    write_pid(TRAY_PID, os.getpid())
    start_host()

    menu = Gtk.Menu()
    item_restart = Gtk.MenuItem(label="Перезапустить")
    item_restart.connect("activate", restart_host)
    menu.append(item_restart)

    item_sep = Gtk.SeparatorMenuItem()
    menu.append(item_sep)

    item_quit = Gtk.MenuItem(label="Выйти")
    item_quit.connect("activate", quit_app)
    menu.append(item_quit)
    menu.show_all()

    icon_path = resolve_icon()
    ind = AI.Indicator.new(
        "steambooster-linux",
        "steam",
        AI.IndicatorCategory.APPLICATION_STATUS,
    )
    ind.set_status(AI.IndicatorStatus.ACTIVE)
    if os.path.isfile(icon_path):
        ind.set_icon_full(icon_path, "SteamBooster")
    else:
        ind.set_icon("steam")
    ind.set_title("SteamBooster")
    ind.set_menu(menu)

    def _on_signal(signum, _frame):
        quit_app()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
