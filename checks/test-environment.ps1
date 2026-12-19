# Dot-source in a test-only PowerShell process. Do this before starting any test runner.
$testBase = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { [IO.Path]::GetTempPath() }
$testHome = Join-Path $testBase ("cacer-checks-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $testHome -ErrorAction Stop | Out-Null
foreach ($name in @("tmp", "local", "roaming")) {
    New-Item -ItemType Directory -Path (Join-Path $testHome $name) -ErrorAction Stop | Out-Null
}
$env:TEMP = Join-Path $testHome "tmp"
$env:TMP = $env:TEMP
$env:LOCALAPPDATA = Join-Path $testHome "local"
$env:APPDATA = Join-Path $testHome "roaming"
$env:CACER_ENGINE_DIR = $null
$env:CAMOUFOX_INSTALL_DIR = $null
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUTF8 = "1"
Write-Host "Isolated Cacer test directory $testHome"
