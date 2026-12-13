$ErrorActionPreference = 'Stop'
$appFolder = $PSScriptRoot
$pythonPath = (Get-Command pythonw.exe -ErrorAction Stop).Source
$shell = New-Object -ComObject WScript.Shell
$results = @()
foreach ($folder in @([Environment]::GetFolderPath('Startup'), [Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {
    $linkPath = Join-Path $folder 'Sprachball.lnk'
    if (Test-Path -LiteralPath $linkPath) {
        $existing = $shell.CreateShortcut($linkPath)
        if ($existing.Arguments -ne ('"' + (Join-Path $appFolder 'desktop.py') + '"')) {
            throw "Vorhandene fremde Verknuepfung bleibt unveraendert: $linkPath"
        }
    }
    $link = $shell.CreateShortcut($linkPath)
    $link.TargetPath = $pythonPath
    $link.Arguments = '"' + (Join-Path $appFolder 'desktop.py') + '"'
    $link.WorkingDirectory = $appFolder
    $link.Description = 'Sprachball (Rand-Leiste): Strg+Alt+F9 startet/stoppt das Diktat, Pfeil klappt am Rand ein.'
    $link.WindowStyle = 7
    $link.Save()
    $read = $shell.CreateShortcut($linkPath)
    $results += [PSCustomObject]@{Path=$linkPath;Target=$read.TargetPath;Arguments=$read.Arguments;WorkingDirectory=$read.WorkingDirectory;Exists=(Test-Path -LiteralPath $linkPath)}
}
$results | ConvertTo-Json
