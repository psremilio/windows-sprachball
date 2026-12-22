$ErrorActionPreference = 'Stop'
$appFolder = $PSScriptRoot
$venvPython = Join-Path $appFolder '.venv\Scripts\pythonw.exe'
if (Test-Path -LiteralPath $venvPython) {
    $pythonPath = $venvPython
} else {
    $pythonPath = (Get-Command pythonw.exe -ErrorAction Stop).Source
}
$shell = New-Object -ComObject WScript.Shell
$results = @()
foreach ($folder in @([Environment]::GetFolderPath('Startup'), [Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {
    $linkPath = Join-Path $folder 'Sprachball.lnk'
    if (Test-Path -LiteralPath $linkPath) {
        $existing = $shell.CreateShortcut($linkPath)
        if ($existing.Arguments -ne ('"' + (Join-Path $appFolder 'desktop.py') + '"')) {
            throw "Existing shortcut points elsewhere and will not be overwritten: $linkPath"
        }
    }
    $link = $shell.CreateShortcut($linkPath)
    $link.TargetPath = $pythonPath
    $link.Arguments = '"' + (Join-Path $appFolder 'desktop.py') + '"'
    $link.WorkingDirectory = $appFolder
    $link.Description = 'Windows Sprachball: Ctrl+Alt+F9 starts/stops dictation; arrow collapses to edge.'
    $link.WindowStyle = 7
    $link.Save()
    $read = $shell.CreateShortcut($linkPath)
    $results += [PSCustomObject]@{Path=$linkPath;Target=$read.TargetPath;Arguments=$read.Arguments;WorkingDirectory=$read.WorkingDirectory;Exists=(Test-Path -LiteralPath $linkPath)}
}
$results | ConvertTo-Json
