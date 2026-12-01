# تشغيل راصد اعتماد على Windows (الواجهة + العامل) في الخلفية.
# يُستدعى تلقائيًا عند تسجيل الدخول من مجلد بدء التشغيل، ويمكن تشغيله يدويًا.
# لا يشغّل نسخة ثانية إذا كانت تعمل مسبقًا.
# -Open: يفتح التطبيق في المتصفح بعد التأكد من جاهزيته (تستخدمه أيقونة سطح المكتب).
param([switch]$Open)
$ErrorActionPreference = 'Stop'
$root = Resolve-Path (Join-Path $PSScriptRoot '..\..')
$py   = Join-Path $root '.venv\Scripts\python.exe'
# البيانات والأسرار والسجلات في ‎%USERPROFILE%\.rased‎ لا في AppData: تطبيق Claude يرى نسخة افتراضية
# خاصة من AppData، فيختلف ما تراه العمليات المشغّلة منه عما تراه المشغّلة من سطح المكتب أو عند بدء Windows.
$home_ = Join-Path $env:USERPROFILE '.rased'
$log  = Join-Path $home_ 'logs'
New-Item -ItemType Directory -Force $log | Out-Null
$env:PYTHONIOENCODING = 'utf-8'
$env:RASED_DATA_DIR    = Join-Path $home_ 'data'
$env:RASED_SECRETS_DIR = Join-Path $home_ 'secrets'
# تشغيل محلي على هذا الجهاز فقط (127.0.0.1): بلا كلمة مرور
$env:RASED_AUTH = 'off'
# مزامنة «سأتقدم لها» مع أسرار مستودع GitHub (تنبيهات الجوال عبر ntfy) — تتطلب gh مسجّل الدخول
$env:RASED_GITHUB_REPO = 'anm2r/anm2r.github.io'

function Test-RasedRunning([string]$sub) {
    $procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue
    return [bool]($procs | Where-Object { $_.CommandLine -like "*-m rased $sub*" })
}

function Start-RasedPart([string]$sub, [string[]]$extra, [string]$name) {
    if (Test-RasedRunning $sub) { return }
    $argList = @('-m', 'rased', $sub) + $extra
    Start-Process -FilePath $py -ArgumentList $argList -WorkingDirectory $root -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $log "$name.out.log") -RedirectStandardError (Join-Path $log "$name.log")
}

Start-RasedPart 'serve'  @('--host', '127.0.0.1', '--port', '8080') 'web'
Start-RasedPart 'worker' @() 'worker'

if ($Open) {
    $url = 'http://127.0.0.1:8080'
    for ($i = 0; $i -lt 40; $i++) {
        try { Invoke-WebRequest "$url/healthz" -UseBasicParsing -TimeoutSec 2 | Out-Null; break }
        catch { Start-Sleep -Milliseconds 500 }
    }
    Start-Process "$url/"
}
