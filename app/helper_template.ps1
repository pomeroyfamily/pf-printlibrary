# Print Library helper installer (Windows). Lets the Print Library page open files in your slicers and open
# folders in Explorer. Installs for the current user only - no admin needed.
#
#   Install / update:  right-click this file > Run with PowerShell
#                      (or: powershell -ExecutionPolicy Bypass -File Install-PrintLibraryHelper.ps1)
#   Remove:            powershell -ExecutionPolicy Bypass -File Install-PrintLibraryHelper.ps1 -Uninstall
#
# Your slicers are listed in %LOCALAPPDATA%\PrintLibrary\config.json. Run this again after installing a new
# slicer, or edit that file (name + exe path). The name is what Print Library's Settings > Slicers refers to.
param([switch]$Uninstall)

$ErrorActionPreference = 'Stop'
$Dir = Join-Path $env:LOCALAPPDATA 'PrintLibrary'
$Key = 'HKCU:\Software\Classes\printlibrary'
$AllowedRoots = '__ALLOWED_ROOTS_JSON__' | ConvertFrom-Json

if ($Uninstall) {
    if (Test-Path $Key) { Remove-Item $Key -Recurse -Force }
    if (Test-Path $Dir) { Remove-Item $Dir -Recurse -Force }
    Write-Host 'Print Library helper removed.'
    return
}

New-Item -ItemType Directory -Force -Path $Dir | Out-Null

# ---------------------------------------------------------------------------------------------------------
# The handler Windows runs for printlibrary:// links
# ---------------------------------------------------------------------------------------------------------
$Handler = @'
param([string]$Link)
$ErrorActionPreference = 'Stop'
$Dir = Join-Path $env:LOCALAPPDATA 'PrintLibrary'
$Log = Join-Path $Dir 'helper.log'
function Write-Log([string]$m) { try { Add-Content -Path $Log -Value ("{0:s} {1}" -f (Get-Date), $m) } catch {} }
function Show-Error([string]$m) {
    Write-Log "ERROR $m"
    try { Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.MessageBox]::Show($m, 'Print Library') | Out-Null } catch {}
}
try {
    $cfg = Get-Content -Raw -Path (Join-Path $Dir 'config.json') | ConvertFrom-Json
    $uri = [System.Uri]$Link
    if ($uri.Scheme -ne 'printlibrary') { throw "Not a Print Library link." }
    $action = $uri.Host.ToLowerInvariant()
    $q = @{}
    foreach ($pair in $uri.Query.TrimStart('?').Split('&')) {
        if (-not $pair) { continue }
        $kv = $pair.Split('=', 2)
        $q[[System.Uri]::UnescapeDataString($kv[0])] = if ($kv.Count -gt 1) { [System.Uri]::UnescapeDataString($kv[1].Replace('+', ' ')) } else { '' }
    }
    $path = [string]$q['path']
    if (-not $path) { throw "The link has no file path." }
    if ($path -match '\.\.') { throw "Refused a path containing '..': $path" }
    $full = [System.IO.Path]::GetFullPath($path)

    # only inside the folders Print Library knows about
    $inside = $false
    foreach ($r in @($cfg.allowed_roots)) {
        $root = ([string]$r).TrimEnd('\', '/')
        if ($root -and ($full.Equals($root, 'OrdinalIgnoreCase') -or $full.StartsWith($root + '\', 'OrdinalIgnoreCase'))) { $inside = $true }
    }
    if (-not $inside) { throw "That file isn't in a Print Library folder ($($cfg.allowed_roots -join ', ')):`n$full" }

    if ($action -eq 'folder') {
        if (Test-Path -LiteralPath $full -PathType Leaf) {
            Start-Process -FilePath 'explorer.exe' -ArgumentList ('/select,"' + $full + '"')
        } elseif (Test-Path -LiteralPath $full -PathType Container) {
            Start-Process -FilePath 'explorer.exe' -ArgumentList ('"' + $full + '"')
        } else { throw "Not found (is the drive connected?):`n$full" }
        Write-Log "folder $full"
        return
    }
    if ($action -ne 'open') { throw "Unknown action '$action'." }

    $ext = [System.IO.Path]::GetExtension($full).ToLowerInvariant()
    if (@('.3mf', '.stl', '.obj', '.step', '.stp') -notcontains $ext) { throw "Only model files can be opened ($ext)." }
    if (-not (Test-Path -LiteralPath $full -PathType Leaf)) { throw "Not found (is the drive connected?):`n$full" }

    $want = [string]$q['slicer']
    $slicer = $null
    if ($want) {
        $slicer = @($cfg.slicers) | Where-Object { $_.name -ieq $want } | Select-Object -First 1
        if (-not $slicer) { $slicer = @($cfg.slicers) | Where-Object { $_.name -ilike "*$want*" -or $want -ilike "*$($_.name)*" } | Select-Object -First 1 }
    }
    if ($slicer -and (Test-Path -LiteralPath $slicer.exe -PathType Leaf)) {
        Start-Process -FilePath $slicer.exe -ArgumentList ('"' + $full + '"')
        Write-Log "open $full with $($slicer.name)"
    } else {
        if ($want) { Write-Log "slicer '$want' not configured; using the Windows default app" }
        Start-Process -FilePath $full
        Write-Log "open $full with default app"
    }
} catch {
    Show-Error $_.Exception.Message
}
'@
Set-Content -Path (Join-Path $Dir 'handler.ps1') -Value $Handler -Encoding UTF8

# ---------------------------------------------------------------------------------------------------------
# Find installed slicers (keeps anything you added by hand)
# ---------------------------------------------------------------------------------------------------------
$ConfigPath = Join-Path $Dir 'config.json'
$slicers = @()
if (Test-Path $ConfigPath) {
    try { $slicers = @((Get-Content -Raw $ConfigPath | ConvertFrom-Json).slicers) } catch { $slicers = @() }
}
$patterns = @('bambu-studio.exe', 'orca-slicer.exe', '*orca*.exe', '*slicer*.exe', 'snapmaker*.exe',
              'elegoo*.exe', 'flashforge*.exe', 'orca-flashforge*.exe', 'anycubic*.exe', 'prusa-slicer.exe',
              'creality*print*.exe', 'cura.exe', 'ultimaker-cura.exe')
$skip = 'unins|uninstall|update|crash|helper|console|setup'
$bases = @($env:ProgramFiles, ${env:ProgramFiles(x86)}, (Join-Path $env:LOCALAPPDATA 'Programs')) | Where-Object { $_ -and (Test-Path $_) }
foreach ($b in $bases) {
    foreach ($d in Get-ChildItem -Path $b -Directory -ErrorAction SilentlyContinue) {
        $exes = Get-ChildItem -Path $d.FullName -Filter *.exe -File -ErrorAction SilentlyContinue |
            Where-Object { $n = $_.Name.ToLowerInvariant(); ($patterns | Where-Object { $n -like $_ }) -and ($n -notmatch $skip) }
        foreach ($e in $exes) {
            if (-not ($slicers | Where-Object { $_.exe -ieq $e.FullName })) {
                $slicers += [pscustomobject]@{ name = $d.Name; exe = $e.FullName }
            }
        }
    }
}
$cfg = [pscustomobject]@{ allowed_roots = @($AllowedRoots); slicers = @($slicers) }
$cfg | ConvertTo-Json -Depth 4 | Set-Content -Path $ConfigPath -Encoding UTF8

# ---------------------------------------------------------------------------------------------------------
# Register printlibrary:// for this user
# ---------------------------------------------------------------------------------------------------------
New-Item -Path $Key -Force | Out-Null
Set-ItemProperty -Path $Key -Name '(Default)' -Value 'URL:Print Library'
Set-ItemProperty -Path $Key -Name 'URL Protocol' -Value ''
New-Item -Path "$Key\shell\open\command" -Force | Out-Null
$cmd = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + (Join-Path $Dir 'handler.ps1') + '" "%1"'
Set-ItemProperty -Path "$Key\shell\open\command" -Name '(Default)' -Value $cmd

Write-Host ''
Write-Host 'Print Library helper installed.' -ForegroundColor Green
Write-Host ('Folders it may open: ' + ($AllowedRoots -join ', '))
Write-Host 'Slicers found:'
if ($slicers.Count -eq 0) { Write-Host '  (none - add them to ' $ConfigPath ')' }
foreach ($s in $slicers) { Write-Host ('  ' + $s.name + '  ->  ' + $s.exe) }
Write-Host ''
Write-Host 'The first time you click Open in the browser it asks to allow "printlibrary" links - tick "Always allow".'
