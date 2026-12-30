# Install Orca Pod on Windows (PowerShell):
#   irm https://raw.githubusercontent.com/annoyingprompt24/orca-pod/main/install.ps1 | iex
# Installs the latest release into %LOCALAPPDATA%\orca-pod (no admin rights) and adds `orcapod` (and `orch`) to your user PATH.
# Re-running it installs the latest release again. Orca Pod then updates itself from the overview.
$ErrorActionPreference = 'Stop'

$Repo = if ($env:ORCH_REPO) { $env:ORCH_REPO } else { 'annoyingprompt24/orca-pod' }
$Api  = if ($env:ORCH_UPDATE_API) { $env:ORCH_UPDATE_API.TrimEnd('/') } else { 'https://api.github.com' }
$Root = if ($env:ORCH_APP_DIR) { Split-Path $env:ORCH_APP_DIR } else { Join-Path $env:LOCALAPPDATA 'orca-pod' }
$App  = if ($env:ORCH_APP_DIR) { $env:ORCH_APP_DIR } else { Join-Path $Root 'app' }
$Bin  = Join-Path $Root 'bin'

# Python 3.10+: the py launcher first, then python on PATH
$Py = $null
foreach ($name in 'py', 'python') {
    $exe = Get-Command $name -ErrorAction SilentlyContinue
    if (-not $exe) { continue }
    $pyArgs = @()
    if ($name -eq 'py') { $pyArgs += '-3' }
    $pyArgs += '-c', 'import sys; print(sys.executable); sys.exit(sys.version_info < (3, 10))'
    $out = & $exe.Source @pyArgs 2>$null
    if ($LASTEXITCODE -eq 0 -and $out) { $Py = ($out | Select-Object -Last 1).Trim(); break }
}
if (-not $Py) {
    Write-Error "Orca Pod needs Python 3.10 or newer. Install it with:  winget install --id Python.Python.3.12 -e   then run this again."
}

Write-Host "Installing Orca Pod from github.com/$Repo into $App"
New-Item -ItemType Directory -Force -Path $App, (Join-Path $App 'versions'), $Bin | Out-Null
$headers = @{ 'User-Agent' = 'orca-pod-installer'; 'Accept' = 'application/vnd.github+json' }
$rel = Invoke-RestMethod -Uri "$Api/repos/$Repo/releases/latest" -Headers $headers
$version = $rel.tag_name.TrimStart('v')
if ($version -notmatch '^\d+\.\d+\.\d+$') { Write-Error "unexpected release tag $($rel.tag_name)" }
$zname = "orca-pod-$version.zip"
$zAsset = $rel.assets | Where-Object name -eq $zname
$sAsset = $rel.assets | Where-Object name -eq 'SHA256SUMS'
if (-not $zAsset -or -not $sAsset) { Write-Error "release $($rel.tag_name) is missing $zname or SHA256SUMS" }

$tmp = Join-Path ([IO.Path]::GetTempPath()) ("orca-pod-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    $zip = Join-Path $tmp $zname
    Invoke-WebRequest -Uri $zAsset.browser_download_url -OutFile $zip -Headers @{ 'User-Agent' = 'orca-pod-installer' }
    $sums = (Invoke-WebRequest -Uri $sAsset.browser_download_url -Headers @{ 'User-Agent' = 'orca-pod-installer' }).Content
    if ($sums -is [byte[]]) { $sums = [Text.Encoding]::UTF8.GetString($sums) }
    $want = ($sums -split "`n" | Where-Object { $_.Trim().EndsWith($zname) } | Select-Object -First 1) -split '\s+' | Select-Object -First 1
    $got = (Get-FileHash -Algorithm SHA256 $zip).Hash.ToLower()
    if (-not $want -or $want.ToLower() -ne $got) { Write-Error 'download does not match its SHA256 checksum; nothing was installed' }
    $dest = Join-Path $App "versions\$version"
    if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }
    Expand-Archive -Path $zip -DestinationPath $dest
} finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}
$cur = Join-Path $App 'current'
if ((Test-Path $cur) -and ((Get-Content $cur -Raw).Trim() -ne $version)) { Copy-Item $cur (Join-Path $App 'previous') -Force }
Set-Content -Path $cur -Value $version -Encoding ascii
Copy-Item (Join-Path $dest 'launcher.py') (Join-Path $App 'launcher.py') -Force

foreach ($cmd in 'orcapod', 'orch') {
    Set-Content -Path (Join-Path $Bin "$cmd.cmd") -Encoding ascii -Value "@`"$Py`" `"$App\launcher.py`" %*"
}
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if (($userPath -split ';') -notcontains $Bin) {
    [Environment]::SetEnvironmentVariable('Path', (($userPath.TrimEnd(';'), $Bin) -join ';').TrimStart(';'), 'User')
    Write-Host "Added $Bin to your PATH (open a new terminal)."
}
Write-Host "Installed Orca Pod $version. Run: orcapod"
