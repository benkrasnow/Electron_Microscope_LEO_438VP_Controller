# Make the desktop shortcut "LEO 438VP": starts the bridge without a console window (its status
# window shows instead), starts the OBI applet server if it is not running, and opens the page.
# If the bridge is already running it only brings its window forward and opens the page.
#   powershell -ExecutionPolicy Bypass -File webui\tools\make_shortcut.ps1 [-Python C:\Python310\pythonw.exe]
param([string]$Python = "")

$webui = Split-Path -Parent $PSScriptRoot
if (-not $Python) {
    $py = (Get-Command python -ErrorAction SilentlyContinue).Source
    if ($py) { $Python = Join-Path (Split-Path $py) "pythonw.exe" }
}
if (-not $Python -or -not (Test-Path $Python)) { throw "pythonw.exe not found: pass -Python <path to pythonw.exe>" }

$lnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "LEO 438VP.lnk"
$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath = $Python
$s.Arguments = "`"$(Join-Path $webui 'bridge.py')`" --open --start-obi"
$s.WorkingDirectory = $webui
$s.Description = "LEO 438VP SEM: bridge (control box, OBI, jobs) and the web page"
$s.IconLocation = "$(Join-Path $webui 'icons\leo438vp.ico'),0"     # drawn by tools/make_icon.py
$s.Save()
"Made $lnk"
