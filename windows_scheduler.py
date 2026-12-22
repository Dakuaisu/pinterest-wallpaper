"""Per-user Windows Task Scheduler adapter for wallpaper rotation."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Final
from xml.etree import ElementTree as ET

_NAMESPACE: Final = "http://schemas.microsoft.com/windows/2004/02/mit/task"
_MARKER: Final = "io.github.dakuaisu.pinwall.scheduler"
_SCRIPT: Final = r"""
$ErrorActionPreference = 'Stop'
try {
    [Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $request = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $name = 'Pinwall-' + $sid
    $service = New-Object -ComObject 'Schedule.Service'
    $service.Connect()
    $folder = $service.GetFolder('\')
    $task = $null
    foreach ($candidate in $folder.GetTasks(1)) {
        if ($candidate.Name -eq $name) { $task = $candidate }
    }
    if ($null -ne $task) {
        $security = [System.Security.AccessControl.RawSecurityDescriptor]::new($task.GetSecurityDescriptor(1))
        $principal = $task.Definition.Principal.UserId
        if ($principal -notmatch '^S-1-') {
            $principal = ([System.Security.Principal.NTAccount]::new($principal)).Translate(
                [System.Security.Principal.SecurityIdentifier]).Value
        }
        # Windows makes the Administrators group the owner of tasks created from an elevated prompt.
        if (@($sid, 'S-1-5-32-544') -notcontains $security.Owner.Value -or $principal -ne $sid -or $task.Definition.RegistrationInfo.Description -ne 'io.github.dakuaisu.pinwall.scheduler') {
            throw 'Existing task does not belong to this user and application'
        }
    }
    if ($request.operation -eq 'install') {
        $xml = $request.xml.Replace('PINWALL_CURRENT_USER_SID', $sid)
        $flags = 2
        if ($null -ne $task) { $flags = 4 }
        $null = $folder.RegisterTask($name, $xml, $flags, $sid, $null, 3)
    } elseif ($request.operation -eq 'uninstall') {
        if ($null -ne $task) { $folder.DeleteTask($name, 0) }
    } elseif ($null -eq $task) {
        [Console]::Out.Write('missing')
    } elseif (-not $task.Enabled -or $task.Definition.Principal.LogonType -ne 3 -or $task.Definition.Principal.RunLevel -ne 0 -or $task.Definition.Settings.MultipleInstances -ne 2 -or $task.Definition.Triggers.Count -ne 1 -or -not $task.Definition.Triggers.Item(1).Enabled -or $task.Definition.Triggers.Item(1).Repetition.Duration) {
        [Console]::Out.Write('disabled')
    } else {
        [Console]::Out.Write($task.Definition.Triggers.Item(1).Repetition.Interval)
    }
} catch {
    [Console]::Error.Write($_.Exception.Message)
    exit 1
}
"""


class SchedulerError(RuntimeError):
    pass


def _invoke(payload: dict[str, str]) -> str:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    powershell = str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    encoded = base64.b64encode(_SCRIPT.encode("utf-16le")).decode("ascii")
    try:
        result = subprocess.run(
            [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8",
            timeout=30, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SchedulerError(f"Task Scheduler invocation failed: {error}") from error
    if result.returncode:
        raise SchedulerError(f"Task Scheduler failed: {result.stderr.strip() or result.returncode}")
    return result.stdout.strip()


def install(interval_minutes: int) -> None:
    """Install or update the current user's interactive repeating task."""
    if type(interval_minutes) is not int or not 1 <= interval_minutes <= 44640:
        raise SchedulerError("Task interval must be an integer between 1 and 44640 minutes")
    try:
        local = os.environ.get("LOCALAPPDATA")
        if not local or not os.path.isabs(local):
            raise SchedulerError("LOCALAPPDATA must be an absolute path")
        directory = Path(local) / "Pinwall"
        directory.mkdir(parents=True, exist_ok=True)
        command = [str(Path(sys.executable).resolve())]
        if not getattr(sys, "frozen", False):
            command.append(str(Path(__file__).resolve().with_name("pinterest_wallpaper.py")))
        command += ["tick", "--log"]
        if any("%" in part for part in [*command, str(directory)]):
            raise SchedulerError("Task launcher paths cannot contain percent signs")
        line = subprocess.list2cmdline(command)
        script = 'CreateObject("WScript.Shell").Run "' + line.replace('"', '""') + '", 0, True\r\n'
        digest = hashlib.sha256(script.encode("utf-8")).hexdigest()[:20]
        launcher = directory / f"tick-{digest}.vbs"
        launcher.write_text(script, encoding="utf-16")
        root = ET.Element("Task", {"version": "1.2", "xmlns": _NAMESPACE})
        info = ET.SubElement(root, "RegistrationInfo")
        ET.SubElement(info, "Description").text = _MARKER
        triggers = ET.SubElement(root, "Triggers")
        trigger = ET.SubElement(triggers, "TimeTrigger")
        ET.SubElement(trigger, "Enabled").text = "true"
        ET.SubElement(trigger, "StartBoundary").text = (datetime.now(timezone.utc) + timedelta(seconds=15)).astimezone().isoformat(timespec="seconds")
        repeat = ET.SubElement(trigger, "Repetition")
        ET.SubElement(repeat, "Interval").text = f"PT{interval_minutes}M"
        principals = ET.SubElement(root, "Principals")
        principal = ET.SubElement(principals, "Principal", {"id": "Author"})
        ET.SubElement(principal, "UserId").text = "PINWALL_CURRENT_USER_SID"
        ET.SubElement(principal, "LogonType").text = "InteractiveToken"
        ET.SubElement(principal, "RunLevel").text = "LeastPrivilege"
        settings = ET.SubElement(root, "Settings")
        ET.SubElement(settings, "MultipleInstancesPolicy").text = "IgnoreNew"
        ET.SubElement(settings, "DisallowStartIfOnBatteries").text = "false"
        ET.SubElement(settings, "StopIfGoingOnBatteries").text = "false"
        ET.SubElement(settings, "ExecutionTimeLimit").text = "PT0S"
        actions = ET.SubElement(root, "Actions", {"Context": "Author"})
        action = ET.SubElement(actions, "Exec")
        ET.SubElement(action, "Command").text = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wscript.exe")
        ET.SubElement(action, "Arguments").text = subprocess.list2cmdline(["//B", "//NoLogo", str(launcher)])
        _invoke({"operation": "install", "xml": ET.tostring(root, encoding="unicode"), "launcher": str(launcher)})
    except OSError as error:
        raise SchedulerError(f"Cannot prepare Task Scheduler launcher: {error}") from error


def uninstall() -> None:
    """Remove the current user's task, if it exists."""
    _invoke({"operation": "uninstall"})


def interval() -> int | None:
    """Return the installed task interval in minutes, or None if absent."""
    value = _invoke({"operation": "interval"})
    if value == "missing":
        return None
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", value)
    if match:
        days, hours, minutes = (int(part or 0) for part in match.groups())
        total = days * 1440 + hours * 60 + minutes
        if 1 <= total <= 44640:
            return total
    raise SchedulerError(f"Task Scheduler returned an unusable interval: {value!r}")
