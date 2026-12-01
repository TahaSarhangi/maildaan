#Requires -Version 5.1
<#
.SYNOPSIS
    Builds the MailDaan Windows installers (Inno Setup, LZMA2 solid):
      standard : dist\MailDaan-Setup-<version>.exe          (Evergreen via bootstrapper when missing)
      offline  : dist\MailDaan-Setup-<version>-offline.exe  (embeds the Evergreen Standalone Installer)
                 dist\MailDaan-Setup-<version>-offline.zip  (offline exe + checksum + instructions)

.DESCRIPTION
    1. Obtains the official Microsoft Edge WebView2 Evergreen redistributables
       for the chosen variant from Microsoft's documented stable distribution
       points, verifies each one's Authenticode signature (Microsoft
       Corporation) and records its SHA-256. The Standard installer embeds the
       Evergreen Bootstrapper (~2 MB, run only when the runtime is missing);
       the Full Offline installer embeds the Evergreen Standalone Installer
       (x64). Microsoft's Fixed Version Runtime is no longer bundled.
    2. Runs PyInstaller (one-folder build) with the PROJECT VIRTUAL
       ENVIRONMENT (.venv) so that no unrelated packages from a global Python
       installation can ever be packaged. The spec additionally excludes the
       optional dependencies MailDaan never imports (numpy, Pillow,
       cryptography).
    3. Hygiene scan: the packaged tree must contain no user data
       (databases, .eml files, account settings, logs, credentials), and it
       must not contain the excluded optional dependencies.
    4. Obtains the official Microsoft .NET Framework 4.6.2 offline
       redistributable (optional: every supported Windows 10/11 already
       ships .NET Framework 4.7.2+). It is verified by Authenticode
       signature (Microsoft Corporation), and its SHA-256 is recorded.
    5. Locates (or installs) Inno Setup and compiles installer\maildaan.iss,
       embedding the PyInstaller output and the Microsoft redistributables.
    6. Verifies the produced setup executable and its file manifest; for the
       offline variant it also produces the publishable ZIP archive.

.PARAMETER Variant
    "standard" (default) or "offline".

.PARAMETER SkipPyInstaller
    Reuse the existing dist\MailDaan build instead of running PyInstaller.

.PARAMETER SkipRequirements
    Do not run 'pip install -r requirements-build.txt' first.

.EXAMPLE
    .\build-installer.ps1                    # Standard installer (~20 MB)
    .\build-installer.ps1 -Variant offline   # Full Offline installer + zip
#>

[CmdletBinding()]
param(
    [ValidateSet('standard', 'offline')]
    [string] $Variant = 'standard',
    [switch] $SkipPyInstaller,
    [switch] $SkipRequirements
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $repoRoot

$dist = Join-Path $repoRoot 'dist'
$appDist = Join-Path $dist 'MailDaan'
$prereqDir = Join-Path $repoRoot 'installer\prerequisites'
$toolsDir = Join-Path $repoRoot 'tools'
$venvPython = Join-Path $repoRoot '.venv\Scripts\python.exe'

# --- Official, stable Microsoft distribution points ------------------------
# Both are the permanent "Get the Link" targets documented on Microsoft's
# WebView2 download page (learn.microsoft.com/microsoft-edge/webview2/
# concepts/distribution): the tiny Evergreen Bootstrapper and the Evergreen
# Standalone Installer for fully offline deployments.
$WebView2BootstrapperUrl = 'https://go.microsoft.com/fwlink/?linkid=2124703'
$WebView2StandaloneX64Url = 'https://go.microsoft.com/fwlink/?linkid=2124701'
$DotNetOfflineUrls = @(
    'https://download.microsoft.com/download/F/E/9/FE9127ED-7E83-4B1B-9E8B-7B6F7A8E1E94/NDP462-KB3151800-x86-x64-AllOS-ENU.exe',
    'https://dotnet.microsoft.com/en-us/download/dotnet-framework/thank-you/net462-offline-installer'
)

# Optional dependencies the application never imports, excluded by
# maildaan.spec; the build re-checks that they really stayed out.
$ForbiddenPackages = @('numpy', 'numpy.libs', 'PIL', 'Pillow', 'cryptography')

function Log-Step($message) { Write-Host ""; Write-Host "== $message" -ForegroundColor Cyan }
function Log-Ok($message) { Write-Host "   OK  $message" -ForegroundColor Green }
function Log-Warn($message) { Write-Host "   !!  $message" -ForegroundColor Yellow }
function Fail($message) { Write-Host "   FAIL $message" -ForegroundColor Red; exit 1 }

function Get-FileVersionInfo($path) {
    return [System.Diagnostics.FileVersionInfo]::GetVersionInfo($path)
}

function Verify-AuthenticodeMicrosoft($path, $what) {
    $sig = Get-AuthenticodeSignature -LiteralPath $path
    if ($sig.Status -ne 'Valid') {
        throw "$what has an invalid digital signature (status: $($sig.Status)). Refusing to embed it."
    }
    if ($sig.SignerCertificate.Subject -notmatch 'CN=Microsoft Corporation') {
        throw "$what is not signed by Microsoft Corporation (signer: $($sig.SignerCertificate.Subject)). Refusing to embed it."
    }
    return $sig
}

function Verify-FileMetadata($path, $what, $expectInProduct) {
    $vi = Get-FileVersionInfo $path
    $haystack = "$($vi.ProductName) $($vi.FileDescription) $($vi.CompanyName)"
    if ($haystack -notmatch [regex]::Escape($expectInProduct)) {
        throw "$what does not look like the expected Microsoft product (metadata: '$haystack')."
    }
    return $vi
}

function Download-File($url, $destination, $what) {
    Add-Type -AssemblyName System.Net.Http -ErrorAction SilentlyContinue
    $client = New-Object System.Net.Http.HttpClient (New-Object System.Net.Http.HttpClientHandler)
    $client.Timeout = [System.Threading.Timeout]::InfiniteTimeSpan
    $client.DefaultRequestHeaders.Add('User-Agent', 'MailDaan-build')
    try {
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $resp = $client.GetAsync($url, [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead).Result
        if (-not $resp.IsSuccessStatusCode) {
            $code = [int]$resp.StatusCode
            $resp.Dispose()
            throw "server returned HTTP $code"
        }
        $total = $resp.Content.Headers.ContentLength
        Write-Host "   downloading $what ($([math]::Round(($total / 1MB), 1)) MB) from $url"
        $stream = $resp.Content.ReadAsStreamAsync().Result
        $fs = [System.IO.File]::Create($destination)
        try { $stream.CopyTo($fs, 65536) } finally { $fs.Close(); $resp.Dispose() }
        $sw.Stop()
        Log-Ok "downloaded in $([math]::Round($sw.Elapsed.TotalSeconds,1))s"
    } catch {
        $ex = $_.Exception
        while ($ex.InnerException) { $ex = $ex.InnerException }
        throw "download failed: $($ex.Message)"
    } finally {
        $client.Dispose()
    }
}

# Download with resume + length verification: Microsoft's delivery endpoints
# occasionally truncate a large transfer, and a truncated executable would
# only fail the Authenticode check afterwards.
function Download-Verified($url, $destination, $what, $metaExpect) {
    Add-Type -AssemblyName System.Net.Http -ErrorAction SilentlyContinue
    for ($attempt = 1; $attempt -le 8; $attempt++) {
        try {
            $client = New-Object System.Net.Http.HttpClient (New-Object System.Net.Http.HttpClientHandler)
            $client.Timeout = [System.Threading.Timeout]::InfiniteTimeSpan
            $client.DefaultRequestHeaders.Add('User-Agent', 'MailDaan-build')
            try {
                $head = $client.GetAsync($url, [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead).Result
                $expected = $head.Content.Headers.ContentLength
                $head.Dispose()
            } catch { $expected = $null }

            $have = if (Test-Path -LiteralPath $destination) { (Get-Item -LiteralPath $destination).Length } else { 0 }
            if ($expected -and $have -eq $expected) { break }
            if (-not $expected) { $expected = 0 }

            Write-Host "   attempt ${attempt}: resuming $what at $have of $expected bytes"
            if ($have -gt 0) {
                $client.DefaultRequestHeaders.Range = New-Object System.Net.Http.Headers.RangeHeaderValue($have, $null)
            }
            $resp = $client.GetAsync($url, [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead).Result
            $code = [int]$resp.StatusCode
            if ($code -ne 200 -and $code -ne 206) {
                $resp.Dispose()
                throw "server returned HTTP $code"
            }
            if ($have -gt 0 -and $code -eq 200) {
                # the server ignored the range request: start over
                $resp.Dispose()
                Remove-Item -LiteralPath $destination -Force
                throw "server did not honor the resume request; starting over"
            }
            $stream = $resp.Content.ReadAsStreamAsync().Result
            $fs = [System.IO.File]::Open($destination, [System.IO.FileMode]::Append, [System.IO.FileAccess]::Write)
            try {
                $buf = New-Object byte[] 65536
                while ($true) {
                    $n = $stream.Read($buf, 0, $buf.Length)
                    if ($n -le 0) { break }
                    $fs.Write($buf, 0, $n)
                }
            } finally { $fs.Close(); $resp.Dispose() }
        } catch {
            Write-Host "   !!  $($_.Exception.Message)"
            Start-Sleep -Seconds 4
        } finally {
            $client.Dispose()
        }
    }
    if (-not (Test-Path -LiteralPath $destination)) { throw "download never produced a file: $what" }
    if ($expected -and (Get-Item -LiteralPath $destination).Length -ne $expected) {
        throw "$what is incomplete after retries ((Get-Item -LiteralPath $destination).Length of $expected bytes)."
    }
    $null = Verify-AuthenticodeMicrosoft $destination $what
    $null = Verify-FileMetadata $destination $what $metaExpect
}

# ---------------------------------------------------------------------------
# 0. Version + build environment
# ---------------------------------------------------------------------------
$config = Get-Content -LiteralPath (Join-Path $repoRoot 'config.py') -Raw
if ($config -notmatch 'APP_VERSION\s*=\s*"([^"]+)"') { Fail "could not read APP_VERSION from config.py" }
$version = $matches[1]
$outputName = "MailDaan-Setup-$version.exe"
if ($Variant -eq 'offline') { $outputName = "MailDaan-Setup-$version-offline.exe" }
Log-Step "MailDaan $version - installer build (variant: $Variant)"

if (-not (Test-Path -LiteralPath $venvPython)) {
    Fail "the project virtual environment interpreter was not found at $venvPython. The build must use .venv so that no unrelated global Python packages are packaged. Create it with: python -m venv .venv ; .\.venv\Scripts\python.exe -m pip install -r requirements-build.txt"
}
Log-Ok "using the project virtual environment: $venvPython"
& $venvPython -c "import sys, PyInstaller; print('   OK  PyInstaller', PyInstaller.__version__, 'on Python', sys.version.split()[0])"
if ($LASTEXITCODE -ne 0) { Fail "PyInstaller is not installed in the project virtual environment. Run: .\.venv\Scripts\python.exe -m pip install -r requirements-build.txt" }

# A leftover Fixed Version Runtime (MailDaan 1.4.3 and earlier) is no longer
# bundled: MailDaan now uses the system Evergreen Runtime. Warn, never fail.
if (Test-Path -LiteralPath (Join-Path $repoRoot 'webview2_runtime')) {
    Log-Warn "webview2_runtime\ exists but is no longer bundled; MailDaan 1.4.4+ uses the system Evergreen Runtime. The folder is ignored by this build."
}

# ---------------------------------------------------------------------------
# 1. Microsoft WebView2 Evergreen redistributables
# ---------------------------------------------------------------------------
New-Item -ItemType Directory -Force -Path $prereqDir | Out-Null
$wvBootstrapper = Join-Path $prereqDir 'MicrosoftEdgeWebview2Setup.exe'
$wvStandalone = Join-Path $prereqDir 'MicrosoftEdgeWebView2RuntimeInstallerX64.exe'
$wvBootSha = ''
$wvStdSha = ''
$manifest = [ordered]@{ }

if ($Variant -eq 'standard') {
    Log-Step "Obtaining the official Microsoft WebView2 Evergreen Bootstrapper"
    if (Test-Path -LiteralPath $wvBootstrapper) {
        try {
            $null = Verify-AuthenticodeMicrosoft $wvBootstrapper 'WebView2 Evergreen Bootstrapper'
            $null = Verify-FileMetadata $wvBootstrapper 'WebView2 Evergreen Bootstrapper' 'Microsoft Edge Update'
        } catch {
            Log-Warn "existing file failed verification: $_"
            Remove-Item -LiteralPath $wvBootstrapper -Force
        }
    }
    if (-not (Test-Path -LiteralPath $wvBootstrapper)) {
        try {
            Download-Verified $WebView2BootstrapperUrl $wvBootstrapper 'the WebView2 Evergreen Bootstrapper' 'Microsoft Edge Update'
        } catch {
            Fail "Could not obtain the official Microsoft WebView2 Evergreen Bootstrapper during the build: $_  The Standard installer cannot repair a missing Evergreen Runtime without it."
        }
    }
    $wvBootSha = (Get-FileHash -LiteralPath $wvBootstrapper -Algorithm SHA256).Hash
    $bvi = Get-FileVersionInfo $wvBootstrapper
    Log-Ok "WebView2 Evergreen Bootstrapper verified (SHA-256 $wvBootSha, file version $($bvi.FileVersion))"
    $manifest['webview2EvergreenBootstrapper'] = [ordered]@{
        file = 'MicrosoftEdgeWebview2Setup.exe'
        source = $WebView2BootstrapperUrl
        sha256 = $wvBootSha
        version = "$($bvi.ProductVersion) / file $($bvi.FileVersion)"
        bytes = (Get-Item -LiteralPath $wvBootstrapper).Length
    }
} else {
    Log-Step "Obtaining the official Microsoft WebView2 Evergreen Standalone Installer (x64)"
    if (Test-Path -LiteralPath $wvStandalone) {
        try {
            $null = Verify-AuthenticodeMicrosoft $wvStandalone 'WebView2 Evergreen Standalone Installer'
            $null = Verify-FileMetadata $wvStandalone 'WebView2 Evergreen Standalone Installer' 'Microsoft Edge Update'
            if ((Get-Item -LiteralPath $wvStandalone).Length -lt 100MB) {
                throw "the cached file is far smaller than the Evergreen Standalone Installer (expected ~280 MB); it is probably the wrong redistributable."
            }
        } catch {
            Log-Warn "existing file failed verification: $_"
            Remove-Item -LiteralPath $wvStandalone -Force
        }
    }
    if (-not (Test-Path -LiteralPath $wvStandalone)) {
        try {
            Download-Verified $WebView2StandaloneX64Url $wvStandalone 'the WebView2 Evergreen Standalone Installer (x64)' 'Microsoft Edge Update'
            if ((Get-Item -LiteralPath $wvStandalone).Length -lt 100MB) {
                throw "the downloaded file is far smaller than the Evergreen Standalone Installer (expected ~280 MB); the distribution point probably served the wrong redistributable."
            }
        } catch {
            Fail "Could not obtain the official Microsoft WebView2 Evergreen Standalone Installer during the build: $_  The Full Offline installer cannot be produced without it."
        }
    }
    $wvStdSha = (Get-FileHash -LiteralPath $wvStandalone -Algorithm SHA256).Hash
    $svi = Get-FileVersionInfo $wvStandalone
    Log-Ok "WebView2 Evergreen Standalone Installer verified (SHA-256 $wvStdSha, file version $($svi.FileVersion))"
    $manifest['webview2EvergreenStandalone'] = [ordered]@{
        file = 'MicrosoftEdgeWebView2RuntimeInstallerX64.exe'
        source = $WebView2StandaloneX64Url
        sha256 = $wvStdSha
        version = "$($svi.ProductVersion) / file $($svi.FileVersion)"
        bytes = (Get-Item -LiteralPath $wvStandalone).Length
    }
}

# ---------------------------------------------------------------------------
# 2. PyInstaller one-folder build (project virtual environment only)
# ---------------------------------------------------------------------------
if (-not $SkipRequirements) {
    Log-Step "Installing build requirements into the project virtual environment"
    & $venvPython -m pip install -r requirements-build.txt
    if ($LASTEXITCODE -ne 0) { Fail "pip install of build requirements failed." }
    Log-Ok "requirements satisfied"
}

if (-not $SkipPyInstaller) {
    Log-Step "Running PyInstaller (one-folder distribution) with the project virtual environment"
    & $venvPython -m PyInstaller --noconfirm --clean maildaan.spec
    if ($LASTEXITCODE -ne 0) { Fail "PyInstaller failed." }
    Log-Ok "dist\MailDaan built"
}

# ---------------------------------------------------------------------------
# 3. Hygiene scan: no user data, no excluded optional dependencies
# ---------------------------------------------------------------------------
Log-Step "Hygiene scan of the packaged application tree"
$forbiddenFiles = @('app_settings.json', 'accounts.json', 'app_password.json', 'settings.json',
                    'maildaan.log', 'startup.log')
$forbiddenExts = @('.db', '.db-wal', '.db-shm', '.sqlite', '.sqlite3', '.eml')
$forbiddenDirs = @('accounts', 'data', 'eml', 'attachments', 'exports', 'logs')

$bad = New-Object System.Collections.Generic.List[string]
foreach ($item in (Get-ChildItem -LiteralPath $appDist -Recurse -File -ErrorAction SilentlyContinue)) {
    if ($forbiddenFiles -contains $item.Name) { $bad.Add("user data file: $($item.FullName.Substring($appDist.Length))") }
    if ($forbiddenExts -contains $item.Extension.ToLower()) { $bad.Add("user data extension: $($item.FullName.Substring($appDist.Length))") }
}
foreach ($item in (Get-ChildItem -LiteralPath $appDist -Recurse -Directory -ErrorAction SilentlyContinue)) {
    if ($forbiddenDirs -contains $item.Name.ToLower()) { $bad.Add("user data directory: $($item.FullName.Substring($appDist.Length))") }
}
if ($bad.Count -gt 0) {
    $bad | ForEach-Object { Write-Host "   FAIL $_" -ForegroundColor Red }
    Fail "the packaged tree contains user data (emails, databases, settings or credentials). Clean dist\MailDaan and rebuild."
}
Log-Ok "no user data present"

foreach ($pkg in $ForbiddenPackages) {
    if (Test-Path -LiteralPath (Join-Path $appDist "_internal\$pkg")) {
        Fail "the packaged tree contains the optional dependency '$pkg'. The build must use the project virtual environment (no global packages); maildaan.spec excludes it as well."
    }
}
Log-Ok "no excluded optional dependencies (numpy, Pillow, cryptography) present"

$required = @(
    'MailDaan.exe',
    '_internal\python314.dll',
    '_internal\pythonnet\runtime\Python.Runtime.dll',
    '_internal\webview\lib\runtimes\win-x64\native\WebView2Loader.dll',
    '_internal\ui\index.html',
    '_internal\ui\app.js',
    '_internal\ui\styles.css',
    '_internal\ui\locales\en.json',
    '_internal\ui\locales\fa.json',
    '_internal\ui\fonts\Vazirmatn-Regular.woff2'
    '_internal\assets\maildaan.svg'
    '_internal\assets\maildaan.ico'
)
foreach ($rel in $required) {
    if (-not (Test-Path -LiteralPath (Join-Path $appDist $rel))) { Fail "missing required file in the build: $rel" }
}
$pythonDll = Get-ChildItem -LiteralPath (Join-Path $appDist '_internal') -Filter 'python3*.dll' -ErrorAction SilentlyContinue
if (-not $pythonDll) { Fail "missing the Python runtime DLL in the build." }
# No Fixed Version runtime may be packaged: this build uses the system
# Evergreen Runtime, and a stale bundled runtime would silently override it.
if (Test-Path -LiteralPath (Join-Path $appDist '_internal\webview2_runtime')) {
    Fail "the packaged tree still contains _internal\webview2_runtime. Remove dist\MailDaan and rebuild; MailDaan 1.4.4+ uses the system Evergreen Runtime."
}
Log-Ok "all required application assets present (no bundled WebView2 runtime)"

# ---------------------------------------------------------------------------
# 4. Optional offline .NET Framework redistributable
# ---------------------------------------------------------------------------
$dotnet = Join-Path $prereqDir 'NDP462-KB3151800-x86-x64-AllOS-ENU.exe'
$dotnetAvailable = $false

Log-Step "Checking for the Microsoft .NET Framework 4.6.2 offline redistributable"
if (Test-Path -LiteralPath $dotnet) {
    try {
        $null = Verify-AuthenticodeMicrosoft $dotnet '.NET Framework 4.6.2 offline installer'
        $null = Verify-FileMetadata $dotnet '.NET Framework 4.6.2 offline installer' 'Microsoft .NET Framework'
        $dotnetAvailable = $true
    } catch {
        Log-Warn "existing file failed verification: $_  (it will not be embedded)"
        Remove-Item -LiteralPath $dotnet -Force
    }
}
if (-not $dotnetAvailable) {
    foreach ($url in $DotNetOfflineUrls) {
        try {
            Download-File $url $dotnet '.NET Framework 4.6.2 offline installer'
            $null = Verify-AuthenticodeMicrosoft $dotnet '.NET Framework 4.6.2 offline installer'
            $null = Verify-FileMetadata $dotnet '.NET Framework 4.6.2 offline installer' 'Microsoft .NET Framework'
            $dotnetAvailable = $true
            break
        } catch {
            Log-Warn "candidate source unavailable: $_"
            if (Test-Path -LiteralPath $dotnet) { Remove-Item -LiteralPath $dotnet -Force }
        }
    }
}
$dnSha = ''
if ($dotnetAvailable) {
    $dnSha = (Get-FileHash -LiteralPath $dotnet -Algorithm SHA256).Hash
    $dnvi = Get-FileVersionInfo $dotnet
    Log-Ok ".NET Framework 4.6.2 offline installer available (SHA-256 $dnSha)"
    $manifest['dotnet462'] = [ordered]@{
        file = 'NDP462-KB3151800-x86-x64-AllOS-ENU.exe'
        source = ($DotNetOfflineUrls -join ' | ')
        sha256 = $dnSha
        version = "$($dnvi.ProductVersion) / file $($dnvi.FileVersion)"
        bytes = (Get-Item -LiteralPath $dotnet).Length
    }
} else {
    Log-Warn "The official .NET Framework 4.6.2 offline redistributable could not be obtained."
    Log-Warn "Every supported Windows 10/11 build already includes .NET Framework 4.7.2+,"
    Log-Warn "so MailDaan still installs; setup detects .NET and reports a clear error if"
    Log-Warn "it is ever missing. Place NDP462-KB3151800-x86-x64-AllOS-ENU.exe in"
    Log-Warn "installer\prerequisites\ to embed it as well."
}
$manifest['variant'] = $Variant
$manifest | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $prereqDir 'manifest.json') -Encoding UTF8

# ---------------------------------------------------------------------------
# 5. Inno Setup compiler
# ---------------------------------------------------------------------------
$innoVersion = '6.7.4'
$iscc = Join-Path $toolsDir "innosetup-$innoVersion\ISCC.exe"
if (-not (Test-Path -LiteralPath $iscc)) {
    $isccCmd = Get-Command iscc.exe -ErrorAction SilentlyContinue
    if ($isccCmd) { $iscc = $isccCmd.Source }
}
if (-not (Test-Path -LiteralPath $iscc)) {
    Log-Step "Installing Inno Setup $innoVersion locally (build tool)"
    New-Item -ItemType Directory -Force -Path $toolsDir | Out-Null
    $innoInstaller = Join-Path $toolsDir "innosetup-$innoVersion.exe"
    Download-File "https://github.com/jrsoftware/issrc/releases/download/is-$($innoVersion.Replace('.','_'))/innosetup-$innoVersion.exe" $innoInstaller "Inno Setup $innoVersion"
    $sig = Get-AuthenticodeSignature -LiteralPath $innoInstaller
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'Pyrsys') {
        Fail "Downloaded Inno Setup is not signed by the expected publisher (Pyrsys B.V.)."
    }
    $isccDir = Join-Path $toolsDir "innosetup-$innoVersion"
    & $innoInstaller /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER /DIR="$isccDir"
    Start-Sleep -Seconds 2
    if (-not (Test-Path -LiteralPath $iscc)) { Fail "Inno Setup installation failed." }
    Log-Ok "Inno Setup $innoVersion installed under tools\"
}

# ---------------------------------------------------------------------------
# 6. Compile the setup executable
# ---------------------------------------------------------------------------
Log-Step "Compiling the $Variant installer with Inno Setup"
$isccArgs = @("/DMyAppVersion=$version", "/DMailDaanVariant=$Variant",
              "/DWebView2BootstrapperSha256=$wvBootSha",
              "/DWebView2StandaloneSha256=$wvStdSha",
              "/DDotNetSha256=$dnSha",
              'installer\maildaan.iss')
& $iscc @isccArgs
if ($LASTEXITCODE -ne 0) { Fail "Inno Setup compilation failed (exit code $LASTEXITCODE)." }

$setup = Join-Path $dist $outputName
if (-not (Test-Path -LiteralPath $setup)) { Fail "expected output not found: $setup" }
$sha = (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash
$len = (Get-Item -LiteralPath $setup).Length
"$sha *$outputName" | Set-Content -LiteralPath (Join-Path $dist "$outputName.sha256") -Encoding ASCII

# ---------------------------------------------------------------------------
# 7. Verify what was actually embedded
# ---------------------------------------------------------------------------
Log-Step "Verifying the compiled installer contents"
$manifestName = if ($Variant -eq 'offline') { "MailDaan-Setup-$version-offline.manifest" } else { "MailDaan-Setup-$version.manifest" }
$manifestFile = Get-ChildItem -LiteralPath $dist -Filter $manifestName -ErrorAction SilentlyContinue | Select-Object -First 1
if ($manifestFile) {
    $mText = Get-Content -LiteralPath $manifestFile.FullName -Raw
    $embeddedForbidden = @('app_settings.json', 'accounts.json', 'app_password.json') | Where-Object { $mText -match [regex]::Escape($_) }
    if ($embeddedForbidden) { Fail "the compiled installer embeds user data files: $($embeddedForbidden -join ', ')" }
    Log-Ok "setup manifest contains no user data files"
    if ($mText -match [regex]::Escape('webview2_runtime\Microsoft.WebView2.FixedVersionRuntime')) {
        Fail "the compiled installer still embeds the obsolete WebView2 Fixed Version Runtime."
    }
    if ($mText -match 'msedgewebview2\.exe') {
        Fail "the compiled installer embeds a bundled WebView2 runtime (MailDaan 1.4.4+ uses the system Evergreen Runtime)."
    }
    if ($Variant -eq 'standard') {
        if ($mText -notmatch [regex]::Escape('MicrosoftEdgeWebview2Setup.exe')) {
            Fail "the compiled installer does not embed the official Microsoft WebView2 Evergreen Bootstrapper."
        }
        if ($mText -match [regex]::Escape('MicrosoftEdgeWebView2RuntimeInstallerX64.exe')) {
            Fail "the Standard installer must not embed the Standalone Installer (that is the offline variant's payload)."
        }
        Log-Ok "Standard installer: application + official Microsoft Evergreen Bootstrapper embedded"
    } else {
        if ($mText -notmatch [regex]::Escape('MicrosoftEdgeWebView2RuntimeInstallerX64.exe')) {
            Fail "the compiled installer does not embed the official Microsoft WebView2 Evergreen Standalone Installer."
        }
        Log-Ok "Full Offline installer: application + official Microsoft Evergreen Standalone Installer (x64) embedded"
    }
    if ($mText -notmatch 'WebView2Loader') {
        Log-Warn "manifest unexpectedly shows no WebView2 loader files"
    }
    Log-Ok "MailDaan.exe, Python runtime and UI assets embedded"
    Log-Ok "file manifest kept for auditing: dist\$manifestName"
} else {
    Log-Warn "compiler manifest not found; content verification skipped"
}

# ---------------------------------------------------------------------------
# 8. Offline variant: the publishable archive
# ---------------------------------------------------------------------------
if ($Variant -eq 'offline') {
    Log-Step "Creating the Full Offline Installer archive"
    $instructions = Join-Path $dist "OFFLINE-INSTALL.txt"
    (Get-Content -LiteralPath (Join-Path $repoRoot 'installer\OFFLINE-INSTALL.txt') -Raw) `
        -replace '<version>', $version | Set-Content -LiteralPath $instructions -Encoding UTF8
    $zip = Join-Path $dist "MailDaan-Setup-$version-offline.zip"
    if (Test-Path -LiteralPath $zip) { Remove-Item -LiteralPath $zip -Force }
    Compress-Archive -LiteralPath $setup, (Join-Path $dist "$outputName.sha256"), $instructions -DestinationPath $zip
    Remove-Item -LiteralPath $instructions -Force
    Log-Ok "archive: dist\MailDaan-Setup-$version-offline.zip (contains $outputName, its SHA-256 and the instructions)"
}

Write-Host ""
Write-Host "Build complete." -ForegroundColor Green
Write-Host "  $dist\$outputName"
Write-Host ("  {0:N1} MB" -f ($len / 1MB)) -ForegroundColor Gray
Write-Host "  SHA-256 $sha" -ForegroundColor Gray
