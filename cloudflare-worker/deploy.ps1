# Topstone Worker - tek tikla kurulum / guncelleme
# Yapar: D1 veritabani olusturur (yoksa), wrangler.toml'a id yazar, semayi uygular,
#        Worker'i deploy eder, ADMIN_TOKEN olusturup secret olarak ayarlar.
# Native wrangler warnings go to stderr; "Stop" would treat them as fatal in Windows PowerShell 5.1.
$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot

function Run-Wrangler {
    param([string[]]$WranglerArgs)
    Write-Host "> npx wrangler $($WranglerArgs -join ' ')" -ForegroundColor DarkGray
    $out = & npx wrangler @WranglerArgs 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) {
        Write-Host $out
        throw "wrangler hata verdi: $($WranglerArgs -join ' ')"
    }
    return $out
}

$DbName = "topstone"
$Toml = Join-Path $PSScriptRoot "wrangler.toml"

Write-Host "`n[1/6] Cloudflare oturumu kontrol ediliyor..." -ForegroundColor Cyan
$who = & npx wrangler whoami 2>&1 | Out-String
if ($who -match "not authenticated|You are not") {
    Write-Host "Oturum yok, tarayici acilacak; Cloudflare'de izin ver." -ForegroundColor Yellow
    & npx wrangler login
    if ($LASTEXITCODE -ne 0) { throw "Giris yapilamadi." }
}

Write-Host "`n[2/6] D1 veritabani hazirlaniyor..." -ForegroundColor Cyan
$dbId = $null
try {
    $listJson = & npx wrangler d1 list --json 2>$null | Out-String
    $list = $listJson | ConvertFrom-Json
    $existing = $list | Where-Object { $_.name -eq $DbName } | Select-Object -First 1
    if ($existing) { $dbId = $existing.uuid }
} catch { }
if (-not $dbId) {
    $created = Run-Wrangler @("d1", "create", $DbName)
    $m = [regex]::Match($created, '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')
    if (-not $m.Success) { Write-Host $created; throw "database_id bulunamadi." }
    $dbId = $m.Value
    Write-Host "Olusturuldu: $dbId" -ForegroundColor Green
} else {
    Write-Host "Zaten var: $dbId" -ForegroundColor Green
}
$tomlText = Get-Content $Toml -Raw
$tomlText = [regex]::Replace($tomlText, 'database_id\s*=\s*"[^"]*"', "database_id = `"$dbId`"")
[System.IO.File]::WriteAllText($Toml, $tomlText, (New-Object System.Text.UTF8Encoding $false))

Write-Host "`n[3/6] Sema uygulaniyor..." -ForegroundColor Cyan
Run-Wrangler @("d1", "execute", $DbName, "--remote", "--file=schema.sql", "--yes") | Out-Null
Write-Host "Tamam." -ForegroundColor Green

Write-Host "`n[4/6] Worker deploy ediliyor..." -ForegroundColor Cyan
$dep = Run-Wrangler @("deploy")
Write-Host ($dep -split "`n" | Where-Object { $_ -match "https://|Uploaded|Deployed|schedule" } | Out-String)

Write-Host "`n[5/6] ADMIN_TOKEN ayarlaniyor..." -ForegroundColor Cyan
$TokenFile = Join-Path $PSScriptRoot ".admin_token"
if (Test-Path $TokenFile) {
    $token = (Get-Content $TokenFile -Raw).Trim()
    Write-Host "Mevcut token kullaniliyor (.admin_token)."
} else {
    $token = [guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N")
    [System.IO.File]::WriteAllText($TokenFile, $token)
}
$token | & npx wrangler secret put ADMIN_TOKEN 2>&1 | Out-Host
if ($LASTEXITCODE -ne 0) { throw "ADMIN_TOKEN ayarlanamadi." }

Write-Host "`n[6/6] Eski KV meta verileri D1'e aktariliyor (tek seferlik)..." -ForegroundColor Cyan
$imported = $false
for ($i = 0; $i -lt 6 -and -not $imported; $i++) {
    try {
        $res = Invoke-RestMethod -Method Post -Uri "https://topstone-telemetry.berkaymhc37.workers.dev/admin/api/import-kv" -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 20
        $res | ConvertTo-Json -Compress | Write-Host
        $imported = $true
    } catch {
        Start-Sleep -Seconds 5   # new secret/version may need a few seconds to propagate
    }
}
if (-not $imported) { Write-Host "Aktarim yapilamadi; deploy.bat'i tekrar calistirabilirsin (tekrar sayim yapmaz)." -ForegroundColor Yellow }

Write-Host "`n=== Bitti ===" -ForegroundColor Green
Write-Host "Saglik:  https://topstone-telemetry.berkaymhc37.workers.dev/health"
Write-Host "Admin:   https://topstone-telemetry.berkaymhc37.workers.dev/admin"
Write-Host "Token:   $token"
Write-Host "(Token cloudflare-worker\.admin_token dosyasinda saklandi, git'e eklenmez.)"
