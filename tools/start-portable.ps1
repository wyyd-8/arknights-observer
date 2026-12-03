$ErrorActionPreference = 'Stop'
$version = (Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot 'current.txt')).Trim()
if ($version -notmatch '^\d+\.\d+\.\d+$') { throw 'Invalid current.txt' }
$bootstrap = Join-Path $PSScriptRoot "versions\$version\start-observer.ps1"
if ($version -eq '0.3.0' -and -not (Test-Path -LiteralPath $bootstrap)) {
    # This release predates the offline runtime and used the system Python launcher.
    & pyw.exe -3 (Join-Path $PSScriptRoot 'launch.pyw') @args
} else {
    & $bootstrap @args
}
