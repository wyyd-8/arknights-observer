$ErrorActionPreference = 'Stop'
$probe = Join-Path $PSScriptRoot 'runtime_check.py'

function Resolve-Runtime([string]$exe) {
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { return }
    # Older Windows PowerShell may turn a failed probe's stderr into a terminating error.
    try {
        $result = & $exe -B $probe 2>$null
        if ($LASTEXITCODE -eq 0) {
            return [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($result))
        }
    } catch { }
}

function Find-SystemPython {
    $paths = @(Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notlike '*\Microsoft\WindowsApps\*' } | ForEach-Object Source)
    $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($launcher) {
        try {
            # Listing registered runtimes does not request an install from the Python manager.
            foreach ($line in (& $launcher.Source -0p 2>$null)) {
                if ($line -match '([A-Za-z]:\\.*?python(?:[0-9.]*)?\.exe)\s*$') { $paths += $Matches[1] }
            }
        } catch { }
    }
    foreach ($candidate in ($paths | Select-Object -Unique)) {
        $resolved = Resolve-Runtime $candidate
        if ($resolved) { return $resolved }
    }
}

function Get-BundledPython {
    $target = Join-Path $PSScriptRoot 'runtime'
    $exe = Join-Path $target 'python.exe'
    if (Resolve-Runtime $exe) { return $exe }
    $payload = Join-Path $PSScriptRoot 'offline'
    $hashes = Get-Content -Raw -LiteralPath (Join-Path $payload 'hashes.json') | ConvertFrom-Json
    foreach ($name in 'python.zip','pillow.zip') {
        $stream = [IO.File]::OpenRead((Join-Path $payload $name))
        $sha = [Security.Cryptography.SHA256]::Create()
        try { $actual = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '') }
        finally { $stream.Dispose(); $sha.Dispose() }
        if ($actual -ne $hashes.$name) { throw "Invalid offline package: $name" }
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $stage = Join-Path $PSScriptRoot ('.runtime-' + [guid]::NewGuid().ToString('N'))
    try {
        [IO.Compression.ZipFile]::ExtractToDirectory((Join-Path $payload 'python.zip'), $stage)
        [IO.Compression.ZipFile]::ExtractToDirectory((Join-Path $payload 'pillow.zip'), (Join-Path $stage 'packages'))
        # Embedded CPython uses an explicit search path, including the version's application modules.
        Set-Content -LiteralPath (Join-Path $stage 'python314._pth') -Encoding Ascii -Value @('python314.zip','.','packages','..')
        if (-not (Resolve-Runtime (Join-Path $stage 'python.exe'))) { throw 'Bundled runtime verification failed.' }
        try { [IO.Directory]::Move($stage, $target) }
        catch { if (-not (Resolve-Runtime $exe)) { throw } }
    } finally {
        if ((Test-Path -LiteralPath $stage) -and ([IO.Path]::GetDirectoryName($stage) -eq $PSScriptRoot)) {
            Remove-Item -LiteralPath $stage -Recurse -Force
        }
    }
    return $exe
}

$python = Find-SystemPython
if (-not $python) { $python = Get-BundledPython }
$pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
$service = Join-Path $PSScriptRoot 'observer_service.py'
$serviceArgs = if ($args.Count) { $args } else { '--open' }
Start-Process -FilePath $pythonw -ArgumentList (@('"' + $service + '"') + $serviceArgs) -WorkingDirectory $PSScriptRoot -WindowStyle Hidden
