"""Install, inspect, and uninstall the lightweight background Hub service
(systemd --user on WSL/Linux, launchd on macOS) and clickable desktop/app
launchers so scrivmark starts with zero bash."""

from __future__ import annotations

from importlib.resources import files as pkg_files
import os
import plistlib
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from . import hub, server
from .errors import ScrivError
from .state import read_json

LABEL = "io.github.bwbrook.scrivmark"
SYSTEMD_UNIT = "scrivmark.service"


def platform_kind() -> str:
    if sys.platform == "darwin":
        return "macos"
    if sys.platform == "linux":
        try:
            if "microsoft" in Path("/proc/version").read_text(errors="replace").lower():
                return "wsl"
        except OSError:
            pass
        return "linux"
    return sys.platform


def _service_path_env() -> str:
    extra = [
        str(Path.home() / ".local" / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    cur = os.environ.get("PATH", "").split(os.pathsep) if os.environ.get("PATH") else []
    out: list[str] = []
    for p in [*cur, *extra]:
        if p and p not in out:
            out.append(p)
    return os.pathsep.join(out)


def _systemd_unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / SYSTEMD_UNIT


def _launchd_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def render_systemd_unit(port: int, python_exe: str | None = None) -> str:
    py = python_exe or sys.executable
    return (
        "[Unit]\n"
        "Description=scrivmark local manuscript review hub\n"
        "After=network.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"ExecStart={shlex.quote(py)} -m scrivmark hub --port {port}\n"
        "Restart=on-failure\n"
        "RestartSec=3\n"
        f'Environment="PATH={_service_path_env()}"\n\n'
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def render_launchd_plist(port: int, python_exe: str | None = None) -> bytes:
    py = python_exe or sys.executable
    log_path = str(Path.home() / "Library" / "Logs" / "scrivmark-hub.log")
    data = {
        "Label": LABEL,
        "ProgramArguments": [py, "-m", "scrivmark", "hub", "--port", str(port)],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "EnvironmentVariables": {"PATH": _service_path_env()},
        "StandardOutPath": log_path,
        "StandardErrorPath": log_path,
    }
    return plistlib.dumps(data)


def _install_service(kind: str, port: int) -> dict:
    if kind in ("linux", "wsl"):
        unit = _systemd_unit_path()
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(render_systemd_unit(port))
        if not shutil.which("systemctl"):
            return {"kind": "systemd", "path": str(unit), "enabled": False, "note": "systemctl not found"}
        p1 = subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, text=True)
        if p1.returncode != 0:
            return {"kind": "systemd", "path": str(unit), "enabled": False,
                    "note": (p1.stderr or p1.stdout).strip() or "systemd --user is not active in this shell"}
        p2 = subprocess.run(["systemctl", "--user", "enable", "--now", SYSTEMD_UNIT], capture_output=True, text=True)
        if p2.returncode != 0:
            return {"kind": "systemd", "path": str(unit), "enabled": False,
                    "note": (p2.stderr or p2.stdout).strip()}
        return {"kind": "systemd", "path": str(unit), "enabled": True}

    if kind == "macos":
        plist = _launchd_plist_path()
        plist.parent.mkdir(parents=True, exist_ok=True)
        plist.write_bytes(render_launchd_plist(port))
        if not shutil.which("launchctl"):
            return {"kind": "launchd", "path": str(plist), "enabled": False, "note": "launchctl not found"}
        uid = os.getuid()
        subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(plist)], capture_output=True)
        p = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist)], capture_output=True, text=True)
        return {"kind": "launchd", "path": str(plist), "enabled": p.returncode == 0,
                **({"note": (p.stderr or p.stdout).strip()} if p.returncode != 0 else {})}

    raise ScrivError(f"Background service installation is not supported on platform {kind!r}.")


def _uninstall_service(kind: str) -> dict:
    if kind in ("linux", "wsl"):
        unit = _systemd_unit_path()
        if shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "disable", "--now", SYSTEMD_UNIT], capture_output=True)
        removed = unit.exists()
        unit.unlink(missing_ok=True)
        if shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        return {"kind": "systemd", "path": str(unit), "removed": removed}
    if kind == "macos":
        plist = _launchd_plist_path()
        if shutil.which("launchctl"):
            uid = os.getuid()
            subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(plist)], capture_output=True)
        removed = plist.exists()
        plist.unlink(missing_ok=True)
        return {"kind": "launchd", "path": str(plist), "removed": removed}
    return {"kind": kind, "removed": False}


def _wsl_win_dir(var: str) -> tuple[str, Path] | None:
    cmd = Path("/mnt/c/Windows/System32/cmd.exe")
    if not cmd.exists():
        return None
    p = subprocess.run([str(cmd), "/c", "echo", f"%{var}%"], capture_output=True, text=True)
    win = p.stdout.strip()
    if p.returncode != 0 or not win or win == f"%{var}%":
        return None
    w = subprocess.run(["wslpath", "-u", win], capture_output=True, text=True)
    if w.returncode != 0:
        return None
    return win, Path(w.stdout.strip())


def _wsl_win_special(folder: str) -> tuple[str, Path] | None:
    """Resolve a Windows Known Folder (e.g. 'Desktop', 'Programs') via PowerShell,
    handling OneDrive-redirected Desktop folders on enterprise Windows."""
    ps = Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
    if not ps.exists():
        return None
    p = subprocess.run([str(ps), "-NoProfile", "-Command", f"[Environment]::GetFolderPath('{folder}')"],
                       capture_output=True, text=True)
    win = p.stdout.strip()
    if p.returncode != 0 or not win:
        return None
    w = subprocess.run(["wslpath", "-u", win], capture_output=True, text=True)
    if w.returncode != 0:
        return None
    return win, Path(w.stdout.strip())


def _wsl_vbs_script(distro: str, port: int, python_exe: str | None = None) -> str:
    py = python_exe or sys.executable
    cmd = f'wsl.exe -d "{distro}" -- "{py}" -m scrivmark hub --ensure --port {port}'
    esc = cmd.replace('"', '""')
    return (
        'Set sh = CreateObject("WScript.Shell")\r\n'
        f'Set job = sh.Exec("{esc}")\r\n'
        'url = Trim(Replace(Replace(job.StdOut.ReadAll, vbCr, ""), vbLf, ""))\r\n'
        'errMsg = job.StdErr.ReadAll\r\n'
        'If job.ExitCode <> 0 Or InStr(url, "http://127.0.0.1:") <> 1 Then\r\n'
        '  MsgBox "Could not open Scrivmark. " & errMsg & url, vbExclamation, "Scrivmark"\r\n'
        '  WScript.Quit 1\r\n'
        'End If\r\n'
        'sh.Run url, 1, False\r\n'
    )


def _install_desktop(kind: str, port: int) -> dict:
    py = sys.executable
    if kind == "wsl":
        distro = os.environ.get("WSL_DISTRO_NAME") or "Ubuntu"
        local_app = _wsl_win_dir("LOCALAPPDATA")
        desktop = _wsl_win_special("Desktop") or (
            (f"{p[0]}\\Desktop", p[1] / "Desktop") if (p := _wsl_win_dir("USERPROFILE")) else None
        )
        programs = _wsl_win_special("Programs") or (
            (f"{r[0]}\\Microsoft\\Windows\\Start Menu\\Programs", r[1] / "Microsoft/Windows/Start Menu/Programs")
            if (r := _wsl_win_dir("APPDATA")) else None
        )
        if not (local_app and (desktop or programs)):
            return {"kind": "windows-wsl", "installed": False, "note": "Could not locate Windows profile directories."}
        win_local, u_local = local_app
        vbs_dir = u_local / "scrivmark"
        vbs_dir.mkdir(parents=True, exist_ok=True)
        vbs_path = vbs_dir / "launch-scrivmark.vbs"
        vbs_path.write_text(_wsl_vbs_script(distro, port, py), encoding="utf-8")
        win_vbs = f"{win_local}\\scrivmark\\launch-scrivmark.vbs"
        ico_path = vbs_dir / "scrivmark.ico"
        ico_path.write_bytes((pkg_files("scrivmark") / "static" / "icon.ico").read_bytes())
        win_ico = f"{win_local}\\scrivmark\\scrivmark.ico"

        targets = []
        if desktop:
            targets.append(f"{desktop[0]}\\Scrivmark.lnk")
        if programs:
            targets.append(f"{programs[0]}\\Scrivmark.lnk")
        ps = Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
        created: list[str] = []
        errors: list[str] = []
        for lnk in targets:
            script = (
                "$ws = New-Object -ComObject WScript.Shell; "
                f"$s = $ws.CreateShortcut('{lnk}'); "
                "$s.TargetPath = 'wscript.exe'; "
                f"$s.Arguments = '\"{win_vbs}\"'; "
                "$s.Description = 'Open scrivmark manuscript review hub'; "
                f"$s.IconLocation = '{win_ico},0'; "
                "$s.Save()"
            )
            r = subprocess.run([str(ps), "-NoProfile", "-Command", script], capture_output=True, text=True)
            if r.returncode == 0:
                created.append(lnk)
            else:
                errors.append((r.stderr or r.stdout).strip())
        # Ask Windows Explorer to refresh shortcut icon caches cleanly
        ie4 = Path("/mnt/c/Windows/System32/ie4uinit.exe")
        if created and ie4.exists():
            subprocess.run([str(ie4), "-show"], capture_output=True)
        return {"kind": "windows-wsl", "installed": bool(created), "script": str(vbs_path),
                "icon": str(ico_path), "shortcuts": created, **({"errors": errors} if errors else {})}

    if kind == "macos":
        app = Path.home() / "Applications" / "Scrivmark.app"
        macos_dir = app / "Contents" / "MacOS"
        res_dir = app / "Contents" / "Resources"
        macos_dir.mkdir(parents=True, exist_ok=True)
        res_dir.mkdir(parents=True, exist_ok=True)
        (res_dir / "Scrivmark.icns").write_bytes((pkg_files("scrivmark") / "static" / "icon.icns").read_bytes())
        plist = {
            "CFBundleName": "Scrivmark",
            "CFBundleDisplayName": "Scrivmark",
            "CFBundleIdentifier": LABEL,
            "CFBundleExecutable": "Scrivmark",
            "CFBundleIconFile": "Scrivmark",
            "CFBundlePackageType": "APPL",
            "LSUIElement": True,
        }
        (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(plist))
        exe = macos_dir / "Scrivmark"
        exe.write_text(
            "#!/bin/sh\n"
            f'url=$(PATH={shlex.quote(_service_path_env())} {shlex.quote(py)} -m scrivmark hub --ensure --port {port} 2>&1) || {{\n'
            "  /usr/bin/osascript -e 'on run argv' -e 'display alert \"Could not open Scrivmark\" message (item 1 of argv)' -e 'end run' \"$url\"\n"
            "  exit 1\n"
            "}\n"
            '/usr/bin/open "$url"\n'
        )
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        os.utime(app, None)
        return {"kind": "macos-app", "installed": True, "shortcuts": [str(app)]}

    if kind == "linux":
        apps = Path.home() / ".local" / "share" / "applications"
        apps.mkdir(parents=True, exist_ok=True)
        icon_dir = Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps"
        icon_dir.mkdir(parents=True, exist_ok=True)
        icon_path = icon_dir / "scrivmark.svg"
        icon_path.write_bytes((pkg_files("scrivmark") / "static" / "icon.svg").read_bytes())
        entry = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Scrivmark\n"
            "Comment=Track changes and comments for Markdown, Quarto, and LaTeX manuscripts\n"
            f'Exec="{py}" -m scrivmark hub --ensure --browser --port {port}\n'
            "Icon=scrivmark\n"
            "Terminal=false\n"
            "Categories=Office;Education;Science;\n"
        )
        paths = [apps / "scrivmark.desktop"]
        if (Path.home() / "Desktop").is_dir():
            paths.append(Path.home() / "Desktop" / "scrivmark.desktop")
        for p in paths:
            p.write_text(entry)
            p.chmod(p.stat().st_mode | stat.S_IXUSR)
        return {"kind": "freedesktop", "installed": True, "icon": str(icon_path),
                "shortcuts": [str(p) for p in paths]}

    return {"kind": kind, "installed": False}


def _uninstall_desktop(kind: str) -> dict:
    removed: list[str] = []
    if kind == "wsl":
        if local_app := _wsl_win_dir("LOCALAPPDATA"):
            for fname in ("launch-scrivmark.vbs", "scrivmark.ico"):
                p = local_app[1] / "scrivmark" / fname
                if p.exists():
                    p.unlink()
                    removed.append(str(p))
        for folder in ("Desktop", "Programs"):
            if target := _wsl_win_special(folder):
                lnk = target[1] / "Scrivmark.lnk"
                if lnk.exists():
                    lnk.unlink()
                    removed.append(str(lnk))
    elif kind == "macos":
        app = Path.home() / "Applications" / "Scrivmark.app"
        if app.exists():
            shutil.rmtree(app)
            removed.append(str(app))
    elif kind == "linux":
        for p in (Path.home() / ".local" / "share" / "applications" / "scrivmark.desktop",
                  Path.home() / "Desktop" / "scrivmark.desktop",
                  Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "scrivmark.svg"):
            if p.exists():
                p.unlink()
                removed.append(str(p))
    return {"removed": removed}


def _rss_mb(pid: int | None) -> float | None:
    if not pid:
        return None
    status_file = Path(f"/proc/{pid}/status")
    if status_file.is_file():
        try:
            for line in status_file.read_text().splitlines():
                if line.startswith("VmRSS:"):
                    kb = int(line.split()[1])
                    return round(kb / 1024, 1)
        except (OSError, ValueError):
            pass
    p = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True)
    if p.returncode == 0 and p.stdout.strip().isdigit():
        return round(int(p.stdout.strip()) / 1024, 1)
    return None


def install(port: int = server.DEFAULT_PORT, service: bool = True, desktop: bool = True) -> dict:
    kind = platform_kind()
    out: dict = {"platform": kind, "port": port, "url": f"http://localhost:{port}"}
    if service:
        out["service"] = _install_service(kind, port)
    if desktop:
        out["desktop"] = _install_desktop(kind, port)
    return out


def uninstall() -> dict:
    kind = platform_kind()
    out: dict = {"platform": kind, "service": _uninstall_service(kind), "desktop": _uninstall_desktop(kind)}
    if server.hub_running_url():
        try:
            server.stop_hub()
            out["stopped_hub"] = True
        except ScrivError:
            out["stopped_hub"] = False
    return out


def status() -> dict:
    kind = platform_kind()
    url = server.hub_running_url()
    saved = read_json(hub.hub_file(), {}) if url else {}
    pid = saved.get("pid") if url else None
    svc_path = _systemd_unit_path() if kind in ("linux", "wsl") else _launchd_plist_path() if kind == "macos" else None
    svc_installed = bool(svc_path and svc_path.exists())
    svc_active = False
    if svc_installed and kind in ("linux", "wsl") and shutil.which("systemctl"):
        svc_active = subprocess.run(["systemctl", "--user", "is-active", SYSTEMD_UNIT], capture_output=True).returncode == 0
    elif svc_installed and kind == "macos" and shutil.which("launchctl"):
        svc_active = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"], capture_output=True).returncode == 0
    return {
        "platform": kind,
        "running": bool(url),
        "url": url,
        "port": saved.get("port"),
        "pid": pid,
        "rss_mb": _rss_mb(pid),
        "service_installed": svc_installed,
        "service_active": svc_active,
        "service_path": str(svc_path) if svc_path else None,
    }
