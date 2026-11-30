# FusionStitch 安裝檢查（新電腦／重灌後用）
# 一項一項檢查，缺的自動補：FFmpeg、NVIDIA 驅動／NVENC、VC++ 執行環境、Tailscale，最後試讀素材、試轉一小段。
# 結果寫在 LOG\安裝檢查報告.txt（有問題可以直接把這份傳給 Claude）。
# 執行：雙擊 FusionStitch 資料夾裡的「安裝檢查.bat」，或程式 LOG 頁的「🩺 安裝檢查」。

$ErrorActionPreference = "Continue"
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
$App  = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent $App
if (-not (Test-Path (Join-Path $Root "FusionStitch.exe"))) {
    # 單獨下載的檢查包被解壓縮在別的地方：找真正的 FusionStitch 資料夾
    $cand = @()
    foreach ($b in @("$env:USERPROFILE\Downloads", "$env:USERPROFILE\Desktop", "$env:USERPROFILE\Documents", "C:\", "D:\", "E:\")) {
        if (Test-Path $b) { $cand += Get-ChildItem $b -Filter FusionStitch.exe -Recurse -Depth 3 -File -ErrorAction SilentlyContinue }
    }
    $cand = $cand | Sort-Object LastWriteTime -Descending
    Write-Host "這個檢查沒有放在 FusionStitch 資料夾裡（$Root）。" -ForegroundColor Yellow
    if ($cand) {
        $i = 1; foreach ($c in $cand) { Write-Host "  $i. $($c.DirectoryName)"; $i++ }
        $k = Read-Host "要檢查哪一個？輸入號碼（直接 Enter = 1）"
        if (-not $k) { $k = 1 }
        $Root = $cand[[int]$k - 1].DirectoryName
    } else {
        $Root = (Read-Host "找不到 FusionStitch.exe，請把 FusionStitch 資料夾拖進來再按 Enter").Trim().Trim('"')
    }
}
$Log  = Join-Path $Root "LOG"
New-Item -ItemType Directory -Force $Log | Out-Null
$Rep  = Join-Path $Log "安裝檢查報告.txt"
$FFd  = Join-Path $Root "tools\ffmpeg"
$FF   = Join-Path $FFd "ffmpeg.exe"
$FP   = Join-Path $FFd "ffprobe.exe"
$lines = New-Object System.Collections.Generic.List[string]
$bad = 0; $warn = 0

function Say($t, $c = "Gray") { Write-Host $t -ForegroundColor $c; $lines.Add($t) }
function OK($t)   { Say "  [OK]   $t" "Green" }
function WARN($t) { $script:warn++; Say "  [注意] $t" "Yellow" }
function BAD($t)  { $script:bad++;  Say "  [問題] $t" "Red" }
function Head($t) { Say ""; Say "■ $t" "Cyan" }
function Ask($q)  { $a = Read-Host "$q (Y/N，直接 Enter = Y)"; return ($a -eq "" -or $a -match "^[yY]") }

# 執行外部程式，有時間限制；回傳 @{code; out; ms; timeout}
function Run($exe, $argList, $sec = 30) {
    $o = [IO.Path]::GetTempFileName(); $e = [IO.Path]::GetTempFileName()
    $sw = [Diagnostics.Stopwatch]::StartNew()
    try {
        $p = Start-Process -FilePath $exe -ArgumentList $argList -NoNewWindow -PassThru -RedirectStandardOutput $o -RedirectStandardError $e
        $null = $p.Handle          # 不先拿 Handle，PowerShell 5.1 之後讀不到結束代碼（會變空白，被誤判成失敗）
        $done = $p.WaitForExit($sec * 1000)
        if (-not $done) { try { $p.Kill() } catch {} }
        $p.WaitForExit(2000) | Out-Null
        $txt = (Get-Content $o -Raw -ErrorAction SilentlyContinue) + (Get-Content $e -Raw -ErrorAction SilentlyContinue)
        return @{ code = $(if ($done) { $p.ExitCode } else { -1 }); out = "$txt"; ms = $sw.ElapsedMilliseconds; timeout = -not $done }
    } catch {
        return @{ code = -2; out = "$_"; ms = $sw.ElapsedMilliseconds; timeout = $false }
    } finally { Remove-Item $o, $e -ErrorAction SilentlyContinue }
}

function HasWinget { return [bool](Get-Command winget -ErrorAction SilentlyContinue) }

Say "FusionStitch 安裝檢查  $(Get-Date -Format 'yyyy-MM-dd HH:mm')" "White"
Say "資料夾：$Root"

# ---------------------------------------------------------------- 1. 電腦
Head "1. 電腦"
try {
    $os = Get-CimInstance Win32_OperatingSystem
    OK "$($os.Caption) $($os.Version)；記憶體 $([math]::Round($os.TotalVisibleMemorySize/1MB,1)) GB；電腦名字 $env:COMPUTERNAME"
} catch { WARN "讀不到系統資訊：$_" }
try {
    $cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1)
    OK "CPU：$($cpu.Name.Trim())（$($cpu.NumberOfLogicalProcessors) 執行緒）"
} catch {}
if ($Root -match "\\Downloads\\|\\下載\\|OneDrive") {
    WARN "FusionStitch 放在「下載」或 OneDrive 裡。建議搬到固定的地方（例如 D:\FusionStitch）再用，OneDrive 同步會拖慢讀檔、鎖住檔案。"
} else { OK "安裝位置 OK" }
try {
    foreach ($d in Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Used -ne $null -and ($_.Used + $_.Free) -gt 0 }) {
        $free = [math]::Round($d.Free / 1GB); $tot = [math]::Round(($d.Used + $d.Free) / 1GB)
        if ($free -lt 50) { WARN "$($d.Name): 只剩 $free GB（共 $tot GB）" } else { OK "$($d.Name): 剩 $free GB（共 $tot GB）" }
    }
} catch {}

# 從網路解壓縮的檔案會被 Windows 標成「來自網際網路」，有時會被擋或很慢：解除封鎖
try {
    $n = 0
    Get-ChildItem $Root -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object {
        if (Get-Item $_.FullName -Stream Zone.Identifier -ErrorAction SilentlyContinue) { Unblock-File $_.FullName; $n++ }
    }
    if ($n) { OK "解除了 $n 個檔案的「來自網際網路」封鎖" } else { OK "檔案沒有被封鎖" }
} catch { WARN "解除封鎖失敗：$_" }

# Windows 11「智慧型應用程式控制」會擋沒有數位簽章的 ffmpeg.exe（擋了之後縮圖、轉檔全部失敗）
try {
    $sac = (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy" -ErrorAction Stop).VerifiedAndReputablePolicyState
    if ($sac -eq 1 -or $sac -eq 2) {
        BAD "Windows「智慧型應用程式控制」是$(if ($sac -eq 1) { '開啟' } else { '評估' })狀態，會擋住 ffmpeg"
        Say "        → 開始 → Windows 安全性 → 應用程式與瀏覽器控制 → 智慧型應用程式控制 → 關閉（Defender 防毒照常保護）" "Yellow"
    } else { OK "智慧型應用程式控制：關閉（不會擋 ffmpeg）" }
} catch {}

# ---------------------------------------------------------------- 2. FFmpeg
Head "2. FFmpeg"
function GetFFmpeg {
    Say "  下載 FFmpeg（約 150 MB，請稍候）…"
    New-Item -ItemType Directory -Force $FFd | Out-Null
    $z = Join-Path $env:TEMP "fs_ffmpeg.zip"; $x = Join-Path $env:TEMP "fs_ffmpeg"
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $rel = Invoke-RestMethod "https://api.github.com/repos/BtbN/FFmpeg-Builds/releases/tags/latest" -UseBasicParsing
        $a = $rel.assets | Where-Object { $_.name -match '^ffmpeg-n\d+\.\d+-latest-win64-gpl-\d+\.\d+\.zip$' } |
             Sort-Object { [version]($_.name -replace '.*-gpl-', '' -replace '\.zip$', '') } | Select-Object -Last 1
        if (-not $a) { $a = $rel.assets | Where-Object { $_.name -eq 'ffmpeg-master-latest-win64-gpl.zip' } }
        $ProgressPreference = "SilentlyContinue"
        Invoke-WebRequest $a.browser_download_url -OutFile $z -UseBasicParsing
        Remove-Item $x -Recurse -Force -ErrorAction SilentlyContinue
        Expand-Archive $z $x -Force
        Get-ChildItem $x -Recurse -Include ffmpeg.exe, ffprobe.exe | Copy-Item -Destination $FFd -Force
        Get-ChildItem $FFd -File | Unblock-File
        OK "已下載 $($a.name)"
    } catch { BAD "下載 FFmpeg 失敗：$_  （可以從舊電腦把 FusionStitch\tools\ffmpeg 整個資料夾複製過來）" }
    finally { Remove-Item $z -ErrorAction SilentlyContinue; Remove-Item $x -Recurse -Force -ErrorAction SilentlyContinue }
}
$ffok = $false
foreach ($f in @($FF, $FP)) {
    if ((Test-Path $f) -and (Get-Item $f).Length -lt 1MB) { WARN "$(Split-Path -Leaf $f) 是空的佔位檔"; Remove-Item $f -Force }
}
if (-not ((Test-Path $FF) -and (Test-Path $FP))) {
    BAD "tools\ffmpeg 裡沒有 ffmpeg.exe / ffprobe.exe"
    if (Ask "  要自動下載 FFmpeg 嗎？") { $script:bad--; GetFFmpeg }
}
if ((Test-Path $FF) -and (Test-Path $FP)) {
    $r = Run $FF "-hide_banner -version" 30
    $r2 = Run $FP "-hide_banner -version" 30
    if ($r.code -eq 0 -and $r2.code -eq 0) {
        OK (($r.out -split "`n")[0].Trim() + "（$($r.ms) ms）")
        if ($r.ms -gt 5000) { WARN "FFmpeg 第一次啟動很慢（$($r.ms) ms）：可能是防毒軟體在掃描，下面可以把資料夾加入排除" }
        $ffok = $true
    } elseif ($r.timeout) {
        BAD "ffmpeg.exe 30 秒都沒有回應（多半是被防毒擋住或在掃描）"
    } else {
        BAD "ffmpeg.exe 跑不起來（代碼 $($r.code)）：$($r.out.Trim() | Select-Object -First 1)"
        if (Ask "  要重新下載 FFmpeg 嗎？") { $script:bad--; GetFFmpeg; $ffok = (Run $FF "-hide_banner -version" 30).code -eq 0 }
    }
}

# ---------------------------------------------------------------- 3. 顯示卡
Head "3. 顯示卡（NVIDIA / NVENC 硬體加速）"
try {
    foreach ($g in Get-CimInstance Win32_VideoController) { Say "  顯示卡：$($g.Name)  驅動 $($g.DriverVersion)" }
} catch {}
$smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if (-not $smi -and (Test-Path "$env:SystemRoot\System32\nvidia-smi.exe")) { $smi = "$env:SystemRoot\System32\nvidia-smi.exe" }
if ($smi) {
    $r = Run "nvidia-smi" "--query-gpu=name,driver_version,memory.total --format=csv,noheader" 20
    if ($r.code -eq 0) {
        OK "NVIDIA：$($r.out.Trim())"
        $dv = 0.0; [double]::TryParse(($r.out -split ",")[1].Trim(), [ref]$dv) | Out-Null
        if ($dv -gt 0 -and $dv -lt 570) { WARN "NVIDIA 驅動 $dv 偏舊，新版 FFmpeg 的 NVENC 可能用不了：到 nvidia.com 或 NVIDIA App 更新驅動" }
    } else { BAD "nvidia-smi 跑不起來：驅動可能沒裝好" }
} else {
    WARN "找不到 NVIDIA 驅動（沒有 NVIDIA 顯示卡也能轉，但會用 CPU，很慢）"
}
if ($ffok) {
    $r = Run $FF "-hide_banner -encoders" 30
    $encs = @("hevc_nvenc", "h264_nvenc", "hevc_qsv", "hevc_amf") | Where-Object { $r.out -match $_ }
    if ($encs) { Say "  FFmpeg 有的硬體編碼器：$($encs -join '、')" }
    $t = Run $FF "-hide_banner -loglevel error -f lavfi -i testsrc2=size=3840x1920:rate=30 -t 2 -c:v hevc_nvenc -preset p5 -f null -" 60
    if ($t.code -eq 0) { OK "NVENC 試轉 4K 2 秒：成功（$($t.ms) ms）" }
    else {
        BAD "NVENC 試轉失敗：$(($t.out.Trim() -split "`n" | Select-Object -Last 2) -join ' / ')"
        Say "        → 通常是驅動太舊：更新 NVIDIA 驅動後重開機，再跑一次這個檢查。" "Yellow"
    }
    $t = Run $FF "-hide_banner -loglevel error -f lavfi -i testsrc2=size=1280x720:rate=30 -t 2 -c:v libx264 -preset veryfast -f null -" 60
    if ($t.code -eq 0) { OK "CPU 試轉：成功（$($t.ms) ms）" } else { BAD "CPU 試轉也失敗：$($t.out.Trim())" }
}

# 筆電（NVIDIA＋Intel 內顯）：讓 FusionStitch 用 NVIDIA 那張
try {
    $gs = @(Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name })
    if (($gs -match "NVIDIA") -and ($gs -match "Intel|AMD Radeon\(TM\) Graphics")) {
        $exe = Join-Path $Root "FusionStitch.exe"
        $k = "HKCU:\Software\Microsoft\DirectX\UserGpuPreferences"
        $cur = (Get-ItemProperty $k -ErrorAction SilentlyContinue).$exe
        if ($cur -eq "GpuPreference=2;") { OK "FusionStitch 已設定用 NVIDIA 顯示卡（高效能）" }
        else {
            New-Item -Path $k -Force -ErrorAction SilentlyContinue | Out-Null
            New-ItemProperty -Path $k -Name $exe -Value "GpuPreference=2;" -PropertyType String -Force | Out-Null
            OK "這台有兩張顯示卡：已設定 FusionStitch 用 NVIDIA（高效能），下次開程式生效"
        }
    }
} catch { WARN "設定高效能顯示卡失敗：$_" }

# 之前 ffmpeg 被擋時記下來的「讀不到畫面」清掉，讓程式重新讀
$fj = Join-Path $Root "Package\thumbs\pair\failed.json"
if (Test-Path $fj) { Remove-Item $fj -Force -ErrorAction SilentlyContinue; OK "清掉之前記下的「讀不到畫面」（下次開程式會重新讀）" }

# ---------------------------------------------------------------- 4. VC++ 執行環境
Head "4. Microsoft VC++ 執行環境"
$vc = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64" -ErrorAction SilentlyContinue
if (-not $vc) { $vc = Get-ItemProperty "HKLM:\SOFTWARE\WOW6432Node\Microsoft\VisualStudio\14.0\VC\Runtimes\x64" -ErrorAction SilentlyContinue }
if ($vc -and $vc.Installed -eq 1) { OK "已安裝 $($vc.Version)" }
else {
    WARN "沒有 VC++ 2015-2022 x64 執行環境"
    if (Ask "  要自動安裝嗎？") {
        if (HasWinget) { winget install --id Microsoft.VCRedist.2015+.x64 -e --silent --accept-package-agreements --accept-source-agreements }
        else {
            $v = Join-Path $env:TEMP "vc_redist.x64.exe"
            Invoke-WebRequest "https://aka.ms/vs/17/release/vc_redist.x64.exe" -OutFile $v -UseBasicParsing
            Start-Process $v "/install /quiet /norestart" -Verb RunAs -Wait
        }
        Say "  已執行安裝" "Green"
    }
}

# ---------------------------------------------------------------- 5. Tailscale（手機遠端）
Head "5. Tailscale（手機遠端用）"
$ts = Get-Command tailscale -ErrorAction SilentlyContinue
if (-not $ts -and (Test-Path "$env:ProgramFiles\Tailscale\tailscale.exe")) { $ts = "$env:ProgramFiles\Tailscale\tailscale.exe" }
if ($ts) {
    $r = Run "$(if ($ts -is [string]) { $ts } else { $ts.Source })" "status --self --peers=false" 15
    if ($r.code -eq 0) { OK "已安裝、已登入：$((($r.out.Trim()) -split "`n")[0])" }
    else { WARN "已安裝但還沒登入：點右下角 Tailscale 圖示登入（跟其他電腦同一個帳號）" }
} else {
    WARN "沒有安裝 Tailscale（只在家裡同一個網路用手機的話可以不裝）"
    if (Ask "  要安裝 Tailscale 嗎？") {
        if (HasWinget) { winget install --id tailscale.tailscale -e --accept-package-agreements --accept-source-agreements }
        else { Start-Process "https://tailscale.com/download/windows" }
        Say "  裝好後點右下角 Tailscale 圖示登入同一個帳號" "Yellow"
    }
}

# ---------------------------------------------------------------- 6. 防毒排除
Head "6. Windows 防毒（Defender）"
try {
    $mp = Get-MpPreference -ErrorAction Stop
    if ($mp.ExclusionPath -contains $Root) { OK "FusionStitch 資料夾已在排除清單" }
    else {
        Say "  防毒每次都會掃描 ffmpeg 和 4K 影片，會讓讀取變慢。"
        if (Ask "  要把 FusionStitch 資料夾加入防毒排除嗎？（需要系統管理員，會跳出確認）") {
            Start-Process powershell "-NoProfile -Command Add-MpPreference -ExclusionPath '$Root'; Add-MpPreference -ExclusionProcess '$FF'" -Verb RunAs -Wait
            OK "已加入排除"
        }
    }
} catch { Say "  （讀不到 Defender 設定，可能用的是別的防毒，略過）" }

# ---------------------------------------------------------------- 7. 試讀素材
Head "7. 試讀 GoPro 素材（找「讀取中」一直不動的原因）"
$src = Read-Host "  把一個 GoPro 素材資料夾拖進這個視窗再按 Enter（直接 Enter = 跳過）"
$src = $src.Trim().Trim('"')
if ($src -and (Test-Path $src)) {
    $mp4 = Get-ChildItem $src -Recurse -Depth 2 -Include *.mp4 -File -ErrorAction SilentlyContinue | Select-Object -First 2
    if (-not $mp4) { BAD "這個資料夾裡（兩層內）找不到 mp4" }
    foreach ($m in $mp4) {
        Say "  $($m.FullName)（$([math]::Round($m.Length/1MB)) MB）"
        $sw = [Diagnostics.Stopwatch]::StartNew()
        try { $fs = [IO.File]::OpenRead($m.FullName); $buf = New-Object byte[] (8MB); [void]$fs.Read($buf, 0, $buf.Length); $fs.Close(); OK "讀檔 8 MB：$($sw.ElapsedMilliseconds) ms" }
        catch { BAD "讀不了這個檔案：$_" }
        if ($sw.ElapsedMilliseconds -gt 3000) { WARN "讀檔很慢：硬碟在睡覺、USB 太慢、或網路磁碟" }
        if ($ffok) {
            $r = Run $FP "-v error -show_entries format=duration:stream=codec_name,width,height -of compact `"$($m.FullName)`"" 60
            if ($r.code -eq 0) { OK "ffprobe：$($r.out.Trim() -replace "`r?`n", ' | ')（$($r.ms) ms）" }
            elseif ($r.timeout) { BAD "ffprobe 60 秒讀不完：這就是「讀取中」不動的原因（硬碟／防毒／檔案壞掉）" }
            else { BAD "ffprobe 讀不了：$($r.out.Trim())" }
            $jpg = Join-Path $env:TEMP "fs_check.jpg"
            $r = Run $FF "-hide_banner -loglevel error -y -ss 1 -i `"$($m.FullName)`" -frames:v 1 -vf scale=480:-2 `"$jpg`"" 60
            if ($r.code -eq 0 -and (Test-Path $jpg)) { OK "取一張預覽圖：成功（$($r.ms) ms）"; Remove-Item $jpg -ErrorAction SilentlyContinue }
            else { BAD "取預覽圖失敗：$($r.out.Trim())" }
        }
    }
} elseif ($src) { BAD "找不到資料夾：$src" }
else { Say "  （跳過）" }

# ---------------------------------------------------------------- 8. 程式紀錄
Head "8. 程式紀錄（最後幾行）"
foreach ($n in @("app_log.txt", "job_log.txt", "update_log.txt")) {
    $p = Join-Path $Log $n
    if (Test-Path $p) {
        Say "  --- $n"
        Get-Content $p -Tail 15 -Encoding UTF8 -ErrorAction SilentlyContinue | ForEach-Object { $lines.Add("    $_") }
    }
}

# ---------------------------------------------------------------- 結果
Say ""
if ($bad) { Say "結果：$bad 個問題、$warn 個注意事項（看上面紅色的）" "Red" }
elseif ($warn) { Say "結果：可以用，有 $warn 個注意事項（看上面黃色的）" "Yellow" }
else { Say "結果：全部 OK，可以開始轉檔了" "Green" }
Say "報告：$Rep"
[IO.File]::WriteAllLines($Rep, $lines, (New-Object Text.UTF8Encoding($true)))
if (Ask "打開報告嗎？") { Start-Process notepad $Rep }
