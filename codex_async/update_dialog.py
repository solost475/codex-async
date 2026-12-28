"""Optional local update prompts. Dismissing a dialog always postpones installation."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

from .paths import is_windows, is_wsl
from .proc import CREATE_NO_WINDOW

# Only the numeric version is substituted into this fixed dialog.
_WINDOWS = """
Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.Application]::EnableVisualStyles()
$window = New-Object System.Windows.Forms.Form
$window.Text = 'codex-async'
$window.StartPosition = 'CenterScreen'
$window.FormBorderStyle = 'FixedDialog'
$window.MaximizeBox = $false
$window.MinimizeBox = $false
$window.ClientSize = New-Object System.Drawing.Size(462,122)
$window.AutoScaleMode = 'Dpi'
$text = New-Object System.Windows.Forms.Label
$text.AutoSize = $true
$text.Left = 20
$text.Top = 21
$zh = (Get-UICulture).Name.StartsWith('zh')
if ($zh) {
    $text.Text = 'codex-async VERSION 已发布。现在更新吗？'
    $labels = @('立即更新', '稍后提醒', '跳过此版本')
} else {
    $text.Text = 'codex-async VERSION is available. Install now?'
    $labels = @('Install now', 'Remind me later', 'Skip this version')
}
$window.Controls.Add($text)
for ($i = 0; $i -lt 3; $i++) {
    $button = New-Object System.Windows.Forms.Button
    $button.Text = $labels[$i]
    $button.Left = 16 + 146 * $i
    $button.Top = 64
    $button.Size = New-Object System.Drawing.Size(138,38)
    $button.DialogResult = @('Yes', 'Cancel', 'No')[$i]
    $window.Controls.Add($button)
    if ($i -eq 1) { $window.CancelButton = $button; $window.AcceptButton = $button }
}
$window.ShowDialog().ToString()
$window.Dispose()
"""


def ask(version: str) -> str:
    """Show a local dialog in the update worker, never in the conversation."""
    if is_windows() or is_wsl():
        if is_windows():
            exe = os.path.join(
                os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
            )
        else:
            exe = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        if os.path.isfile(exe):
            response = subprocess.run(
                [
                    exe,
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    _WINDOWS.replace("VERSION", version),
                ],
                capture_output=True,
                creationflags=CREATE_NO_WINDOW if is_windows() else 0,
                check=True,
                timeout=3600,
            )
            return {b"Yes": "install", b"No": "skip"}.get(response.stdout.strip(), "later")

    message = f"codex-async {version} is available. Install now?"
    if sys.platform == "darwin":
        script = (
            f'display dialog "{message}" buttons {{"Skip this version","Remind me later","Install now"}} '
            'default button "Remind me later" cancel button "Remind me later"'
        )
        response = subprocess.run(
            ["/usr/bin/osascript", "-e", script], capture_output=True, timeout=3600
        )
        return {
            b"button returned:Install now": "install",
            b"button returned:Skip this version": "skip",
        }.get(response.stdout.strip(), "later")
    if shutil.which("zenity"):
        response = subprocess.run(
            [
                "zenity",
                "--question",
                "--title=codex-async",
                "--text",
                message,
                "--ok-label=Install now",
                "--cancel-label=Remind me later",
                "--extra-button=Skip this version",
            ],
            capture_output=True,
            timeout=3600,
        )
        if response.stdout.strip() == b"Skip this version":
            return "skip"
        return "install" if response.returncode == 0 else "later"
    try:
        from tkinter import messagebox
    except ImportError:
        return "later"
    response = messagebox.askyesnocancel(
        "codex-async",
        message + "\nYes: Install now\nNo: Skip this version\nCancel: Remind me later",
        default="cancel",
    )
    return {True: "install", False: "skip", None: "later"}[response]
