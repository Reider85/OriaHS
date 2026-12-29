<#
.SYNOPSIS
    One-file OriaHS installer for Windows (PowerShell 5.1+ / 7).

.DESCRIPTION
    PS-15: parity with install.py / install.sh - same flags, steps, status
    lines and exit codes (0 success, 1 runtime error, 2 usage/preflight error).
    Downloads verified release artifacts, generates random secrets in .env and
    boots the GHCR stack via Docker Compose v2.

.EXAMPLE
    .\install.ps1 -Version 0.1.0 -Dir "$HOME\.oriahs" -ApiPort 8000
    .\install.ps1 -DryRun
    .\install.ps1 -Upgrade -NonInteractive
#>
[CmdletBinding()]
param(
    [string]$Version = "latest",
    [string]$Dir = "",
    [ValidateRange(1, 65535)]
    [int]$ApiPort = 8000,
    [switch]$NonInteractive,
    [switch]$DryRun,
    [switch]$NoStart,
    [string]$Image = "",
    [switch]$Upgrade,
    [switch]$RegenerateSecrets,
    [string]$Repo = "",
    [switch]$Help
)

$ErrorActionPreference = "Stop"

$DefaultRepo = "Reider85/OriaHS"
$ReadTimeoutSeconds = 300
$RequiredAssets = @("docker-compose.yml", "qdrant_collections.yaml", "env.example")
$SecretKeys = @(
    "POSTGRES_PASSWORD", "REDIS_PASSWORD", "QDRANT_API_KEY",
    "MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD",
    "MIGRATION_SNAPSHOT_S3_ACCESS_KEY", "MIGRATION_SNAPSHOT_S3_SECRET_KEY",
    "SEARCH_EVENTS_S3_ACCESS_KEY", "SEARCH_EVENTS_S3_SECRET_KEY",
    "PII_HASH_KEY", "AUTH_KEY_PEPPER", "METRICS_TOKEN", "GRAFANA_PASSWORD"
)
$LoopbackHosts = @("127.0.0.1", "localhost", "::1", "[::1]")

if ([Net.ServicePointManager]::SecurityProtocol.ToString() -notmatch "Tls12") {
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch {}
}

function Write-Status {
    param([ValidateSet("PASS", "FAIL", "WARN", "INFO", "STEP", "DRY-RUN")][string]$Status,
          [string]$Message)
    $color = switch ($Status) {
        "PASS" { "Green" }
        "FAIL" { "Red" }
        "WARN" { "Yellow" }
        default { "Cyan" }
    }
    Write-Host "[$Status] $Message" -ForegroundColor $color
}

function Show-Usage {
    Write-Host @"
One-file OriaHS installer (PS-15)

Usage: .\install.ps1 [options]
  -Version X.Y.Z           release version (default: latest stable)
  -Dir PATH                install directory (default: `$HOME\.oriahs)
  -ApiPort PORT            API host port (default: 8000)
  -NonInteractive          never prompt
  -DryRun                  print plan without disk/network changes
  -NoStart                 prepare files only, do not start containers
  -Image IMAGE             override the GHCR application image
  -Upgrade                 refresh release artifacts and image
  -RegenerateSecrets       rotate secrets in .env (explicit only)
  -Repo OWNER/NAME         GitHub repository (default: Reider85/OriaHS)
  -Help                    show this help

Environment: ORIAHS_REPO (same as -Repo), ORIAHS_API_BASE,
ORIAHS_DOWNLOAD_BASE (loopback only with -DryRun).
Exit codes: 0 success, 1 runtime error, 2 usage/preflight error.
"@
}

function Fail-Install {
    param([string]$Message, [int]$Code = 1)
    Write-Status "FAIL" $Message
    exit $Code
}

if ($Help) { Show-Usage; exit 0 }

$script:RepoValue = if ($Repo) { $Repo } elseif ($env:ORIAHS_REPO) { $env:ORIAHS_REPO } else { $DefaultRepo }
if ($script:RepoValue -notmatch '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$') {
    Fail-Install "invalid -Repo: $script:RepoValue" 2
}
if ($Image -match '\s') { Fail-Install "invalid -Image (no whitespace allowed)" 2 }

if (-not $Dir) { $Dir = Join-Path $HOME ".oriahs" }
$TargetDir = [System.IO.Path]::GetFullPath($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Dir))
$ApiBase = ($env:ORIAHS_API_BASE | ForEach-Object { $_.TrimEnd('/') })
if (-not $ApiBase) { $ApiBase = "https://api.github.com" }

function Assert-SecureUrl {
    param([string]$Url)
    $uri = [Uri]$Url
    if ($uri.Scheme -eq "https") { return }
    if ($DryRun -and $uri.Scheme -eq "http" -and $LoopbackHosts -contains $uri.Host.ToLowerInvariant()) {
        return
    }
    Fail-Install "refusing non-HTTPS URL: $Url"
}

function Invoke-HttpGet {
    param([string]$Url, [switch]$Raw)
    Assert-SecureUrl $Url
    $headers = @{ "User-Agent" = "oriahs-installer/1.0"; "Accept" = "application/vnd.github+json" }
    try {
        if ($Raw) {
            $response = Invoke-WebRequest -Uri $Url -Headers $headers -UseBasicParsing -TimeoutSec 30
            # PS 7: BaseResponse is HttpResponseMessage (RequestMessage.RequestUri);
            # PS 5.1: BaseResponse is HttpWebResponse (ResponseUri). Check final URL
            # after redirects so an HTTPS -> HTTP downgrade is rejected.
            $finalUrl = $response.BaseResponse.RequestMessage.RequestUri.AbsoluteUri
            if (-not $finalUrl) { $finalUrl = $response.BaseResponse.ResponseUri.AbsoluteUri }
            Assert-SecureUrl $finalUrl
            # PS 5.1 returns byte[] for application/octet-stream; PS 7 returns string.
            if ($response.Content -is [byte[]]) { return [Text.Encoding]::UTF8.GetString($response.Content) }
            return [string]$response.Content
        }
        $response = Invoke-RestMethod -Uri $Url -Headers $headers -UseBasicParsing -TimeoutSec 30
        return $response
    } catch {
        Fail-Install "download failed for $Url : $($_.Exception.Message)"
    }
}

function Get-Secret {
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $bytes = New-Object byte[] 32
        $rng.GetBytes($bytes)
    } finally {
        $rng.Dispose()
    }
    return (($bytes | ForEach-Object { $_.ToString("x2") }) -join "")
}

function Get-FileSha256 {
    param([string]$Path)
    return (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLowerInvariant()
}

function Get-EnvValue {
    param([string]$Key, [string]$Fallback = "")
    $envPath = Join-Path $TargetDir ".env"
    if (-not (Test-Path -LiteralPath $envPath)) { return $Fallback }
    $line = Get-Content -LiteralPath $envPath |
        Where-Object { $_ -match "^\s*$([regex]::Escape($Key))=" } |
        Select-Object -Last 1
    if (-not $line) { return $Fallback }
    $value = ($line -split "=", 2)[1].Trim()
    if ($value) { return $value }
    return $Fallback
}

function Get-SumFor {
    param([string]$Name, [string]$SumsText)
    $escaped = [regex]::Escape($Name)
    $pattern = "(?m)^([0-9a-fA-F]{64})[ \t]+\*?${escaped}\r?$"
    $match = [regex]::Match($SumsText, $pattern)
    if ($match.Success) { return $match.Groups[1].Value.ToLowerInvariant() }
    return ""
}

function Resolve-Release {
    if (-not $Version -or $Version -eq "latest") {
        $label = "latest stable release"
        $url = "$ApiBase/repos/$script:RepoValue/releases/latest"
    } else {
        $raw = $Version -replace '^v', ''
        if ($raw -notmatch '^\d+\.\d+\.\d+$') { Fail-Install "invalid -Version: $Version" 2 }
        $Version = "v$raw"
        $label = $Version
        $url = "$ApiBase/repos/$script:RepoValue/releases/tags/$Version"
    }
    Write-Status "STEP" "Resolving $label for $script:RepoValue"
    $data = Invoke-HttpGet $url
    $htmlUrl = [string]$data.html_url
    if ($htmlUrl) {
        $expected = "https://github.com/$script:RepoValue/releases/tag/"
        if (-not $htmlUrl.ToLowerInvariant().StartsWith($expected.ToLowerInvariant())) {
            Fail-Install "release metadata does not belong to $script:RepoValue : $htmlUrl"
        }
    }
    $tag = [string]$data.tag_name
    if ($tag -notmatch '^v\d+\.\d+\.\d+$') { Fail-Install "release tag is not a stable semver tag: $tag" }
    $script:RelTag = $tag
    $script:RelVersion = $tag.Substring(1)
    $script:AssetBase = ($env:ORIAHS_DOWNLOAD_BASE | ForEach-Object { $_.TrimEnd('/') })
    if (-not $script:AssetBase) {
        $script:AssetBase = "https://github.com/$script:RepoValue/releases/download/$tag"
    }
    Assert-SecureUrl $script:AssetBase
}

function Write-Plan {
    param([string]$SumsText)
    Write-Status "STEP" "Dry-run plan (no disk or network changes)"
    Write-Status "DRY-RUN" "Preflight: check docker, docker compose v2, docker daemon"
    Write-Status "DRY-RUN" "Release: $script:RelTag ($script:AssetBase)"
    Write-Status "DRY-RUN" "Target directory: $TargetDir"
    Write-Status "DRY-RUN" "Image: $script:AppImage"
    Write-Status "DRY-RUN" "API URL: http://localhost:$ApiPort/docs"
    foreach ($name in $RequiredAssets) {
        $sum = Get-SumFor $name $SumsText
        if (-not $sum) { $sum = "<from SHA256SUMS>" }
        Write-Status "DRY-RUN" "Artifact: ${name} from $script:AssetBase/$name (SHA-256 from SHA256SUMS, expected $sum)"
    }
    Write-Status "DRY-RUN" "Download SHA256SUMS from $script:AssetBase/SHA256SUMS"
    Write-Status "DRY-RUN" "Verify SHA-256 for: docker-compose.yml, qdrant_collections.yaml, env.example"
    Write-Status "DRY-RUN" "Generate secrets in .env (values hidden): $($SecretKeys -join ', ')"
    Write-Status "DRY-RUN" ".env permissions: 0600"
    Write-Status "DRY-RUN" "docker compose --project-directory $TargetDir -f docker-compose.yml --profile app pull"
    Write-Status "DRY-RUN" "docker compose --project-directory $TargetDir -f docker-compose.yml --profile app up -d"
    Write-Status "DRY-RUN" "CREATE EXTENSION IF NOT EXISTS vector;"
    Write-Status "DRY-RUN" "docker compose run --rm migrate"
    Write-Status "DRY-RUN" "docker compose run --rm init-qdrant"
    Write-Status "DRY-RUN" "wait GET http://127.0.0.1:${ApiPort}/health/ready (timeout ${ReadTimeoutSeconds}s)"
    Write-Status "DRY-RUN" "bootstrap admin API key (printed once, never stored)"
}

function Invoke-Preflight {
    Write-Status "STEP" "Preflight: Docker + Docker Compose v2"
    if ($DryRun) {
        if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
            Write-Status "WARN" "docker not found - a real install would stop here"
        }
        return
    }
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Fail-Install "docker is not installed (https://docs.docker.com/get-docker/)" 2
    }
    $compose = Invoke-Docker @("compose", "version")
    if ($compose.Code -ne 0) {
        Fail-Install "docker compose v2 is not available (v1 'docker-compose' is unsupported)" 2
    }
    $info = Invoke-Docker @("info")
    if ($info.Code -ne 0) { Fail-Install "docker daemon is not running" 2 }
    Write-Status "PASS" "docker and Docker Compose v2 are available"
}

# PowerShell 5.1 turns native stderr into terminating NativeCommandError under
# ErrorActionPreference=Stop; temporarily relax it, as in scripts/infra_up.ps1.
function Invoke-Docker {
    param([string[]]$DockerArgs, [switch]$Capture)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if ($Capture) {
            $output = & docker @DockerArgs 2>&1
        } else {
            & docker @DockerArgs 2>&1 | ForEach-Object { Write-Host $_ }
            $output = @()
        }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    return [pscustomobject]@{ Code = $code; Output = @($output) }
}

function Invoke-Compose {
    param([string[]]$ComposeArgs, [switch]$Capture)
    $all = @("compose", "--project-directory", $TargetDir, "-f", (Join-Path $TargetDir "docker-compose.yml"), "--profile", "app") + $ComposeArgs
    return Invoke-Docker -DockerArgs $all -Capture:$Capture
}

function Assert-ComposeOk {
    param([object]$Result, [string]$Message)
    if ($Result.Code -ne 0) { Fail-Install $Message }
}

function Get-Secrets {
    $values = @{}
    $generated = @()
    foreach ($key in $SecretKeys) {
        $existing = Get-EnvValue $key
        if ($existing -and -not $RegenerateSecrets) {
            $values[$key] = $existing
        } else {
            $values[$key] = Get-Secret
            $generated += $key
        }
    }
    return [pscustomobject]@{ Values = $values; Generated = $generated }
}

function Restrict-EnvPermissions {
    param([string]$Path)
    try {
        $user = $env:USERNAME
        if (-not $user) { throw "cannot determine current user" }
        $result = & icacls $Path /inheritance:r "/grant:r:${user}:(F)" 2>&1
        if ($LASTEXITCODE -ne 0) { throw ($result -join " ") }
        Write-Status "PASS" ".env permissions restricted with icacls"
    } catch {
        Write-Status "WARN" "could not restrict .env permissions: $($_.Exception.Message); set them manually"
    }
}

function New-EnvFile {
    $secrets = Get-Secrets
    $overrides = @{
        API_PORT = [string]$ApiPort
        APP_IMAGE = $script:AppImage
        APP_PULL_POLICY = "always"
    }
    $template = Get-Content -LiteralPath (Join-Path $TargetDir "env.example")
    $lines = New-Object System.Collections.Generic.List[string]
    $seen = New-Object 'System.Collections.Generic.HashSet[string]'

    foreach ($line in $template) {
        $outLine = $line
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=') {
            $key = $Matches[1]
            [void]$seen.Add($key)
            if ($overrides.ContainsKey($key)) {
                $outLine = "${key}=$($overrides[$key])"
            } elseif ($secrets.Values.ContainsKey($key)) {
                $outLine = "${key}=$($secrets.Values[$key])"
            }
        }
        $lines.Add($outLine)
    }
    $extra = @{
        REDIS_PASSWORD = $secrets.Values["REDIS_PASSWORD"]
        MINIO_ROOT_USER = $secrets.Values["MINIO_ROOT_USER"]
        MINIO_ROOT_PASSWORD = $secrets.Values["MINIO_ROOT_PASSWORD"]
        API_PORT = [string]$ApiPort
        APP_IMAGE = $script:AppImage
        APP_PULL_POLICY = "always"
        AUTH_ENABLED = "true"
        AUTH_ALLOW_ANONYMOUS_DEV = "false"
        ENVIRONMENT = "dev"
        DEBUG = "false"
    }
    foreach ($key in $extra.Keys) {
        if (-not $seen.Contains($key)) {
            $lines.Add("${key}=$($extra[$key])")
            [void]$seen.Add($key)
        }
    }
    $existingEnv = Join-Path $TargetDir ".env"
    if (Test-Path -LiteralPath $existingEnv) {
        foreach ($line in (Get-Content -LiteralPath $existingEnv)) {
            if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=' -and -not $seen.Contains($Matches[1])) {
                $lines.Add($line)
                [void]$seen.Add($Matches[1])
            }
        }
    }

    $envPath = Join-Path $TargetDir ".env"
    [System.IO.File]::WriteAllText($envPath, (($lines -join "`n") + "`n"), (New-Object System.Text.UTF8Encoding($false)))
    Restrict-EnvPermissions $envPath
    $generatedText = if ($secrets.Generated.Count -gt 0) { $secrets.Generated -join ', ' } else { "none - existing secrets kept" }
    Write-Status "PASS" ".env ready (generated: $generatedText)"
}

function Initialize-Stack {
    $pgUser = Get-EnvValue "POSTGRES_USER" "postgres"
    $pgDb = Get-EnvValue "POSTGRES_DB" "orlahs"

    Write-Status "STEP" "Pulling and starting the stack (docker compose --profile app up -d)"
    Assert-ComposeOk (Invoke-Compose @("pull")) "docker compose pull failed"
    Assert-ComposeOk (Invoke-Compose @("up", "-d", "--remove-orphans")) "docker compose up failed"
    Write-Status "PASS" "containers started"

    Write-Status "STEP" "PostgreSQL extensions"
    foreach ($ext in @("vector", "pg_trgm", "pgcrypto")) {
        $sql = "CREATE EXTENSION IF NOT EXISTS $ext;"
        $result = Invoke-Compose @("exec", "-T", "postgres", "psql", "-v", "ON_ERROR_STOP=1", "-U", $pgUser, "-d", $pgDb, "-c", $sql) -Capture
        Assert-ComposeOk $result "could not create PostgreSQL extensions"
    }
    Write-Status "PASS" "vector, pg_trgm, pgcrypto available"

    Write-Status "STEP" "Database migrations (alembic upgrade head)"
    Assert-ComposeOk (Invoke-Compose @("run", "--rm", "migrate")) "alembic upgrade head failed"
    Write-Status "PASS" "schema is at head"

    Write-Status "STEP" "Qdrant collection (qdrant_collections.yaml)"
    Assert-ComposeOk (Invoke-Compose @("run", "--rm", "init-qdrant")) "init_qdrant.py failed"
    Write-Status "PASS" "collection matches qdrant_collections.yaml"

    Write-Status "STEP" "Waiting for GET /health/ready on port ${ApiPort} (timeout ${ReadTimeoutSeconds}s)"
    $deadline = (Get-Date).AddSeconds($ReadTimeoutSeconds)
    $ready = $false
    while ((Get-Date) -lt $deadline) {
        try {
            $body = Invoke-RestMethod -Uri "http://127.0.0.1:${ApiPort}/health/ready" -TimeoutSec 5
            if ($body) { $ready = $true; break }
        } catch {
            Start-Sleep -Seconds 3
        }
    }
    if (-not $ready) {
        Fail-Install "/health/ready did not answer within ${ReadTimeoutSeconds}s; inspect: docker compose --profile app logs --tail=50 api"
    }
    Write-Status "PASS" "/health/ready answered OK"

    Write-Status "STEP" "Bootstrapping admin API key (PS-01)"
    $listed = Invoke-Compose @("run", "--rm", "--no-deps", "api", "oriahs-manage-api-keys", "list") -Capture
    Assert-ComposeOk $listed "oriahs-manage-api-keys list failed"
    $hasAdmin = $false
    foreach ($line in @($listed.Output)) {
        $cols = "$line" -split "`t"
        if ($cols.Count -ge 7 -and $cols[1] -eq "admin" -and $cols[6] -eq "true") { $hasAdmin = $true }
    }
    if ($hasAdmin) {
        Write-Status "INFO" "active admin API key already exists (not rotated, not displayed)"
        $script:AdminKey = ""
        return
    }
    $created = Invoke-Compose @("run", "--rm", "--no-deps", "api", "oriahs-manage-api-keys", "create", "--role", "admin", "--name", "bootstrap-admin") -Capture
    Assert-ComposeOk $created "oriahs-manage-api-keys create failed"
    $createdText = $created.Output -join "`n"
    $match = [regex]::Match($createdText, 'API key \(shown once; store it securely\):\s*(\S+)')
    if (-not $match.Success) { Fail-Install "could not extract generated admin API key from CLI output" }
    $script:AdminKey = $match.Groups[1].Value
}

function Invoke-Main {
    Resolve-Release
    $ownerLower = ($script:RepoValue -split '/', 2)[0].ToLowerInvariant()
    $script:AppImage = if ($Image) { $Image } else { "ghcr.io/${ownerLower}/oriahs:$script:RelVersion" }
    Write-Status "INFO" "OriaHS installer - version $script:RelVersion, repo $script:RepoValue, dir $TargetDir, non-interactive: $NonInteractive"

    if ($DryRun) {
        $sums = Invoke-HttpGet "$script:AssetBase/SHA256SUMS" -Raw
        Write-Plan $sums
        return
    }

    Write-Status "STEP" "Downloading and verifying release artifacts"
    if (-not (Test-Path -LiteralPath $TargetDir)) { [void](New-Item -ItemType Directory -Path $TargetDir -Force) }
    $sumsText = Invoke-HttpGet "$script:AssetBase/SHA256SUMS" -Raw
    foreach ($name in $RequiredAssets) {
        if (-not (Get-SumFor $name $sumsText)) { Fail-Install "SHA256SUMS is missing required entry: $name" }
    }
    [System.IO.File]::WriteAllText((Join-Path $TargetDir "SHA256SUMS"), $sumsText, (New-Object System.Text.UTF8Encoding($false)))

    foreach ($name in $RequiredAssets) {
        $expected = Get-SumFor $name $sumsText
        $destination = Join-Path $TargetDir $name
        if (Test-Path -LiteralPath $destination) {
            $actual = Get-FileSha256 $destination
            if ($actual -eq $expected) {
                Write-Status "PASS" "${name} (checksum OK)"
                continue
            }
            if (-not $Upgrade) {
                Fail-Install "$name differs from the release checksum; re-run with -Upgrade to replace it"
            }
        }
        $url = "$script:AssetBase/$name"
        Assert-SecureUrl $url
        Write-Status "INFO" "Downloading $url"
        $part = Join-Path $TargetDir ".$name.part"
        Invoke-WebRequest -Uri $url -Headers @{ "User-Agent" = "oriahs-installer/1.0" } -UseBasicParsing -TimeoutSec 120 -OutFile $part
        $actual = Get-FileSha256 $part
        if ($actual -ne $expected) {
            Fail-Install "SHA-256 mismatch for $name : expected $expected, got $actual"
        }
        Move-Item -LiteralPath $part -Destination $destination -Force
        Write-Status "PASS" "${name} (SHA-256 verified)"
    }
    Write-Status "PASS" "all release artifacts verified (SHA-256)"

    Invoke-Preflight
    New-EnvFile
    if ($NoStart) {
        Write-Status "PASS" "-NoStart: files prepared, containers not started"
        Write-Status "INFO" "Next: docker compose --project-directory $TargetDir -f docker-compose.yml --profile app up -d"
        return
    }

    Initialize-Stack
    Write-Status "PASS" "stack is up"
    Write-Host "  API         http://localhost:${ApiPort}/docs"
    Write-Host "  Version     $script:RelVersion ($script:AppImage)"
    Write-Host "  Directory   $TargetDir"
    if ($script:AdminKey) {
        Write-Host "  Admin API key (shown ONCE; store it securely, it is not saved):"
        Write-Host "  $script:AdminKey"
    } else {
        Write-Host "  Admin API key: existing active key in PostgreSQL (not displayed)"
    }
    Write-Host "  Stop:       docker compose --profile app down -v"
}

Invoke-Main
