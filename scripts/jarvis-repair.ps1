# JARVIS 점검·수리 (PC에서 실행)
# 사용법: PowerShell에서
#   powershell -ExecutionPolicy Bypass -File C:\Users\ryuss\lighthouse-media\scripts\jarvis-repair.ps1
# 하는 일:
#   1) 스케줄러 6종 상태 점검 — 꺼진 작업·다음 실행이 없는 작업을 찾아 (물어본 뒤) 다시 켜기
#   2) 동산교회 백업 폴더 최신 파일 확인 (작업은 성공인데 파일이 안 생기는 문제)
#   3) 최근 로그 끝부분 보여주기
# 게시를 직접 실행하지는 않는다 (SNS 게시는 원래 시간에 스케줄러가 한다).
# 결과는 logs\jarvis-repair-YYYYMMDD-HHmm.txt 에도 저장된다.

$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$Root = Join-Path $env:USERPROFILE "lighthouse-media"
$LogDir = Join-Path $Root "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Report = Join-Path $LogDir ("jarvis-repair-" + (Get-Date -Format "yyyyMMdd-HHmm") + ".txt")
Start-Transcript -Path $Report | Out-Null

# 작업 이름 → 원래 실행 시각 (CLAUDE.md·관제탑 스케줄러 표 기준). 시각이 없으면 반복형.
$Tasks = [ordered]@{
    "LighthouseMedia_BibleCard"   = "06:00"
    "LighthouseMedia_Premium"     = "19:00"
    "LighthouseMedia_DailyReels"  = "12:00"
    "LighthouseMedia_MusicUpload" = ""
    "LighthouseMedia_AutoEngage"  = ""
    "DongsanChurch_DailyBackup"   = "05:30"
}

function Ask($q) {
    $a = Read-Host "$q (Y/N)"
    return ($a -match '^[Yy]')
}

Write-Host "`n===== 1. 스케줄러 점검 =====" -ForegroundColor Cyan
$now = Get-Date
foreach ($name in $Tasks.Keys) {
    $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if (-not $t) { Write-Host "[없음] $name — 작업이 등록돼 있지 않음" -ForegroundColor Red; continue }
    $i = $t | Get-ScheduledTaskInfo
    $last = $i.LastRunTime; $next = $i.NextRunTime
    $stale = $last -and (($now - $last).TotalDays -gt 2) -and $Tasks[$name]
    $expired = @($t.Triggers | Where-Object { $_.EndBoundary -and ([datetime]$_.EndBoundary -lt $now) })
    $line = "{0}  상태={1}  마지막={2}  다음={3}  결과코드={4}" -f $name, $t.State, $last, $next, $i.LastTaskResult
    $bad = ($t.State -eq "Disabled") -or (-not $next) -or $stale -or $expired.Count
    if ($bad) { Write-Host "[문제] $line" -ForegroundColor Yellow } else { Write-Host "[정상] $line" -ForegroundColor Green; continue }

    if ($t.State -eq "Disabled") {
        Write-Host "  → 작업이 꺼져(Disabled) 있습니다."
        if (Ask "  $name 을(를) 다시 켤까요?") { Enable-ScheduledTask -TaskName $name | Out-Null; Write-Host "  켰습니다." -ForegroundColor Green }
    }
    if ($expired.Count) { Write-Host "  → 트리거 종료일이 지났습니다: $($expired[0].EndBoundary)" }
    $at = $Tasks[$name]
    if ($at -and ((-not $next) -or $expired.Count -or $stale)) {
        Write-Host "  → 다음 실행이 잡혀 있지 않거나 며칠째 안 돌았습니다. 기존 트리거:"
        $t.Triggers | ForEach-Object { Write-Host ("     " + $_.CimClass.CimClassName + " 시작=" + $_.StartBoundary + " 종료=" + $_.EndBoundary + " 사용=" + $_.Enabled) }
        if (Ask "  매일 $at 트리거로 다시 설정할까요?") {
            Set-ScheduledTask -TaskName $name -Trigger (New-ScheduledTaskTrigger -Daily -At $at) | Out-Null
            Write-Host "  매일 $at 로 설정했습니다." -ForegroundColor Green
        }
    }
    Write-Host "  실행 명령: " ($t.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)" })
}

Write-Host "`n===== 2. 동산교회 백업 =====" -ForegroundColor Cyan
$bk = Join-Path $env:USERPROFILE "dongsan_backup\daily"
if (Test-Path $bk) {
    $latest = Get-ChildItem $bk | Sort-Object LastWriteTime -Descending | Select-Object -First 3
    $latest | ForEach-Object { Write-Host ("  {0}  {1}" -f $_.LastWriteTime, $_.Name) }
    if ($latest -and (($now - $latest[0].LastWriteTime).TotalDays -gt 2)) {
        Write-Host "  [문제] 최신 백업이 $([int]($now - $latest[0].LastWriteTime).TotalDays)일 전입니다. 작업은 '성공'이지만 파일이 안 생깁니다." -ForegroundColor Yellow
        Write-Host "  (아래 백업 작업 명령과 로그를 Claude에게 보여주세요)"
    }
} else { Write-Host "  [문제] 백업 폴더가 없습니다: $bk" -ForegroundColor Red }
$bt = Get-ScheduledTask -TaskName "DongsanChurch_DailyBackup" -ErrorAction SilentlyContinue
if ($bt) { Write-Host "  백업 작업 명령: " ($bt.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)  (작업폴더: $($_.WorkingDirectory))" }) }

Write-Host "`n===== 3. 최근 로그 (각 끝 15줄) =====" -ForegroundColor Cyan
Get-ChildItem $LogDir -Filter *.log -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 5 | ForEach-Object {
        Write-Host "`n--- $($_.Name)  ($($_.LastWriteTime)) ---"
        Get-Content $_.FullName -Tail 15 -Encoding UTF8
    }

Write-Host "`n===== 끝 =====" -ForegroundColor Cyan
Write-Host "결과 저장: $Report"
Write-Host "YouTube 토큰 재인증이 필요하면:  py scripts\refresh-youtube-token.py  (브라우저 로그인)"
Stop-Transcript | Out-Null
Read-Host "엔터를 누르면 닫힙니다"
