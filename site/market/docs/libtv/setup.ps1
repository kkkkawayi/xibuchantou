# LibTV × 西枢词元 一键配置（Windows）
# 用法：powershell -NoProfile -ExecutionPolicy Bypass -File setup.ps1
# 或：  irm https://api.xibuchantou.com/market/docs/libtv/setup.ps1 | iex
# 注意：本脚本用 return 而不是 exit，通过 irm | iex 运行时不会关掉用户的 PowerShell 会话。
$__oldEAP = $ErrorActionPreference
$ErrorActionPreference = 'Stop'
$Base = if ($env:LIBTV_XISHU_BASE) { $env:LIBTV_XISHU_BASE.TrimEnd('/') } else { 'https://api.xibuchantou.com/market/docs/libtv' }
$GuideUrl = ($Base -replace '/libtv$', '') + '/libtv-setup.html'
if (-not $env:LIBTV_XISHU_PUBLIC_BASE) { $env:LIBTV_XISHU_PUBLIC_BASE = ($Base -replace '/market/docs/libtv$', '') }

function Test-Python {
    param([string]$Exe, [string[]]$Extra = @())
    try {
        $out = & $Exe @Extra -c "import sys; print('OK' if sys.version_info >= (3, 8) else 'OLD')" 2>$null
        return (((($out | Out-String).Trim())) -eq 'OK')
    } catch {
        return $false
    }
}

function Find-PythonIn {
    param([string]$Root)
    if (-not (Test-Path $Root)) { return $null }
    $cands = Get-ChildItem -Path $Root -Filter python.exe -Recurse -ErrorAction SilentlyContinue
    foreach ($c in $cands) {
        if (Test-Python -Exe $c.FullName) { return $c.FullName }
    }
    return $null
}

try {
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
    $App = Join-Path $env:USERPROFILE '.libtv-xishu'
    New-Item -ItemType Directory -Force -Path $App | Out-Null

    $pyExe = $null
    $pyArgs = @()

    foreach ($c in @('python', 'python3')) {
        $cmd = Get-Command $c -ErrorAction SilentlyContinue
        # 跳过 Microsoft Store 的 python.exe 别名（会弹应用商店，不是真 Python）
        if ($cmd -and $cmd.Source -notlike '*\WindowsApps\*') {
            if (Test-Python -Exe $c) { $pyExe = $c; break }
        }
    }
    if (-not $pyExe -and (Get-Command py -ErrorAction SilentlyContinue)) {
        if (Test-Python -Exe 'py' -Extra @('-3')) { $pyExe = 'py'; $pyArgs = @('-3') }
    }
    if (-not $pyExe) {
        foreach ($root in @("$env:LOCALAPPDATA\Programs\Python", "$env:ProgramFiles\Python", 'C:\Python')) {
            $found = Find-PythonIn -Root $root
            if ($found) { $pyExe = $found; break }
        }
    }
    if (-not $pyExe) {
        Write-Host '没有找到 Python 3.8+，尝试用 winget 自动安装…' -ForegroundColor Yellow
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            try {
                winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
            } catch {
                Write-Host "winget 安装失败：$_" -ForegroundColor Yellow
            }
            $found = Find-PythonIn -Root "$env:LOCALAPPDATA\Programs\Python"
            if ($found) { $pyExe = $found }
        }
    }
    if (-not $pyExe) {
        Write-Host '请先安装 Python 3.8+：https://www.python.org/downloads/（安装时勾选 Add Python to PATH）' -ForegroundColor Red
        Write-Host "或者参考图文步骤：$GuideUrl" -ForegroundColor Yellow
        Start-Process 'https://www.python.org/downloads/'
        Read-Host '按回车关闭'
        return
    }

    Write-Host "Python：$pyExe $($pyArgs -join ' ')"
    Write-Host '下载配置向导…'
    $Setup = Join-Path $App 'libtv_xishu_setup.py'
    try {
        Invoke-WebRequest -Uri "$Base/libtv_xishu_setup.py" -UseBasicParsing -OutFile $Setup
    } catch {
        Write-Host "下载配置向导失败：$_" -ForegroundColor Red
        Write-Host '请检查网络 / 代理后重试，或打开下面的地址手动下载：' -ForegroundColor Yellow
        Write-Host "$Base/libtv_xishu_setup.py"
        Read-Host '按回车关闭'
        return
    }
    & $pyExe @pyArgs $Setup
    if ($LASTEXITCODE -ne 0) {
        Write-Host "配置向导退出码：$LASTEXITCODE。可以重试，或参考：$GuideUrl" -ForegroundColor Yellow
    }
    return
} catch {
    Write-Host ''
    Write-Host "安装失败：$_" -ForegroundColor Red
    Write-Host "可以重试，或打开 $GuideUrl 按手动步骤安装。" -ForegroundColor Yellow
    Read-Host '按回车关闭'
    return
} finally {
    # 恢复宿主会话原来的设置，避免 irm | iex 之后把用户终端设成 Stop
    $ErrorActionPreference = $__oldEAP
}
