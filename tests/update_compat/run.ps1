# Runs the printer-software update test on this PC (Windows, Docker Desktop).
# Builds the test image, takes a READ-ONLY copy of the Voron's config, runs
# every stage, and leaves the results in tests\update_compat\results\.
#
# Paste-once, from any folder:
#   powershell -ExecutionPolicy Bypass -File "C:\Users\Mike\Claude Project Files\Autoloader\tests\update_compat\run.ps1"
#
# Optional: -NoPull (use the config copy already cached), -Stages "klipper ks"
param([switch]$NoPull, [string]$Stages = "")

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = (Resolve-Path (Join-Path $here "..\..")).Path
$printer = if ($env:SA_PRINTER) { $env:SA_PRINTER } else { "pi@192.168.1.214" }
$image = "sa-update-compat:bullseye"

function Stop-WithMessage($msg) { Write-Host ""; Write-Host "STOPPED: $msg" -ForegroundColor Red; exit 1 }

# 1. Docker running? Start Docker Desktop if not, and wait for it (max 3 min).
$dockerOk = $false
try { docker info *> $null; $dockerOk = ($LASTEXITCODE -eq 0) } catch {}
if (-not $dockerOk) {
    $dd = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    if (-not (Test-Path $dd)) { Stop-WithMessage "Docker Desktop is not installed." }
    Write-Host "Starting Docker Desktop..."
    Start-Process $dd
    for ($i = 0; $i -lt 36 -and -not $dockerOk; $i++) {
        Start-Sleep -Seconds 5
        try { docker info *> $null; $dockerOk = ($LASTEXITCODE -eq 0) } catch {}
    }
    if (-not $dockerOk) { Stop-WithMessage "Docker Desktop did not come up within 3 minutes." }
}

# 2. A read-only copy of the Voron's config (tar streams it out; nothing on
#    the printer changes). Falls back to the cached copy if unreachable.
$cache = Join-Path $here ".cache\printer"
New-Item -ItemType Directory -Force $cache | Out-Null
$tgz = Join-Path $cache "config.tgz"
if (-not $NoPull) {
    Write-Host "Copying the Voron's config (read-only) from $printer ..."
    $tmp = "$tgz.new"
    cmd /c "ssh -o BatchMode=yes -o ConnectTimeout=10 $printer `"tar czhf - -C ~/printer_data config`" > `"$tmp`" 2>NUL"
    if ($LASTEXITCODE -eq 0 -and (Get-Item $tmp).Length -gt 10000) { Move-Item -Force $tmp $tgz }
    else { Remove-Item -Force $tmp -ErrorAction SilentlyContinue; Write-Host "Printer not reachable - using the cached copy." }
}
if (-not (Test-Path $tgz)) { Stop-WithMessage "No copy of the printer config, and the printer could not be reached." }

# 3. Image, then the run. The first run clones four upstream projects and
#    compiles firmware: expect 20-40 minutes. Later runs reuse the cache.
Write-Host "Building the test image..."
docker build -q -t $image $here | Out-Null
if ($LASTEXITCODE -ne 0) { Stop-WithMessage "docker build failed." }
New-Item -ItemType Directory -Force (Join-Path $here "results") | Out-Null
$inner = 'mkdir -p /work/harness && rsync -a --exclude results /repo/tests/update_compat/ /work/harness/ && find /work/harness -type f ! -name "*.tgz" -exec sed -i "s/\r$//" {} + && exec bash /work/harness/in_container.sh ' + $Stages
docker run --rm -v "${repo}:/repo:ro" -v sa-update-compat-cache:/cache -v "$(Join-Path $here 'results'):/results" $image bash -c $inner
$rc = $LASTEXITCODE

Write-Host ""
if ($rc -eq 0) { Write-Host "ALL CHECKS PASSED." -ForegroundColor Green }
else { Write-Host "Some checks did not pass (exit $rc)." -ForegroundColor Yellow }
Write-Host "Results: $(Join-Path $here 'results\summary.md')"
Write-Host "If something failed, send back the whole summary.md."
exit $rc
