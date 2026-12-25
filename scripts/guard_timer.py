"""User-scoped minute timer. Never enable at boot or request elevation."""

import os
from pathlib import Path
import plistlib
import subprocess
import sys


def windows(name, action, args):
    # Pass paths as data rather than interpolating user input into shell source.
    env = dict(
        os.environ,
        MFG_NAME=name,
        MFG_EXE=args[0],
        MFG_ARGS=subprocess.list2cmdline(args[1:]),
        MFG_ACTION=action,
    )
    command = r"""
$ErrorActionPreference='Stop'
$name=$env:MFG_NAME
$t=Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
if ($t -and ($t.Description -ne "MaaFgo-Agent $name" -or
    $t.Actions[0].Arguments -ne $env:MFG_ARGS -or $t.Actions[0].Execute -ne $env:MFG_EXE)) {
    throw 'Unrelated task or changed command'
}
if ($env:MFG_ACTION -eq 'remove') {
    if ($t) { Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false }
} elseif ($env:MFG_ACTION -eq 'install') {
    if (-not $t) {
        $a=New-ScheduledTaskAction -Execute $env:MFG_EXE -Argument $env:MFG_ARGS
        $r=New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
        $s=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
        $p=New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask -TaskName $name -TaskPath '\' -Action $a -Principal $p -Trigger $r -Settings $s -Description "MaaFgo-Agent $name" | Out-Null
    }
    Start-ScheduledTask -TaskName $name -TaskPath '\'
}
"""
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run(
        [str(shell), "-NoProfile", "-NonInteractive", "-Command", command],
        check=True,
        env=env,
        timeout=25,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def systemd_quote(arg):
    if any(ord(c) < 32 for c in arg):
        raise ValueError("control character in unit argument")
    return (
        '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'
    )


def manage(config, name, action):
    args = [
        sys.executable,
        str(Path(__file__).resolve().with_name("watch_guard.py")),
        "run",
        str(config),
    ]
    if os.name == "nt":
        exe = Path(sys.executable).with_name("pythonw.exe")
        if not exe.exists():
            raise ValueError("install windowless Python or use foreground mode")
        args[0] = str(exe)
        return windows(name, action, args)
    if sys.platform == "darwin":
        folder = Path.home() / "Library/LaunchAgents"
        domain = f"gui/{os.getuid()}"
        files = {
            folder / (name + ".plist"): plistlib.dumps(
                {
                    "Label": name,
                    "ProgramArguments": args,
                    "StartInterval": 60,
                    "RunAtLoad": True,
                    "ProcessType": "Background",
                }
            )
        }
        start = [["launchctl", "bootstrap", domain, str(next(iter(files)))]]
        stop = ["launchctl", "bootout", domain + "/" + name]
    elif sys.platform.startswith("linux"):
        folder = Path.home() / ".config/systemd/user"
        service = (
            "[Service]\nType=oneshot\nTimeoutStartSec=120\nExecStart="
            + " ".join(map(systemd_quote, args))
            + "\n"
        )
        files = {
            folder / (name + ".service"): service.encode(),
            folder
            / (name + ".timer"): b"[Timer]\nOnActiveSec=1s\nOnUnitActiveSec=60s\nAccuracySec=1s\n",
        }
        start = [
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "start", name + ".timer"],
        ]
        stop = ["systemctl", "--user", "stop", name + ".timer"]
    else:
        raise ValueError("use foreground mode on this system")
    for path, data in files.items():
        if path.is_symlink() or (path.exists() and path.read_bytes() != data):
            raise ValueError("unrelated scheduler file")
    if action == "install":
        folder.mkdir(parents=True, exist_ok=True)
        for path, data in files.items():
            if not path.exists():
                with path.open("xb") as f:
                    f.write(data)
        for cmd in start:
            subprocess.run(cmd, check=True, timeout=20)
    else:
        if not any(p.exists() for p in files):
            return
        # launchctl may terminate the running job on bootout. Unlink its exact plist first.
        if sys.platform == "darwin":
            next(iter(files)).unlink(missing_ok=True)
        subprocess.run(stop, check=True, timeout=20)
        if sys.platform.startswith("linux"):
            for path, data in files.items():
                if path.exists() and path.read_bytes() == data:
                    path.unlink()
            subprocess.run(["systemctl", "--user", "daemon-reload"], check=True, timeout=20)
