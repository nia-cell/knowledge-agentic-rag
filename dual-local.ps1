param([ValidateSet("start","stop","check","upgrade","init-auth","init-tenants","new-tenant")][string]$Action="start")
$ErrorActionPreference="Stop"
Set-Location $PSScriptRoot
$env:Path="C:\Program Files\Docker\Docker\resources\bin;$env:Path"
$run=Join-Path $PSScriptRoot '.runtime'
$python=Join-Path $PSScriptRoot 'backend\.venv\Scripts\python.exe'
$flag=Join-Path $run 'dual.state'
$modelFile=Join-Path $run 'dual.model'
$pidFile=Join-Path $run 'dual.pid'
$proc=$null
if(Test-Path $pidFile){
    $proc=Get-Process -Id ([int](Get-Content $pidFile)) -ErrorAction SilentlyContinue
    if($proc -and $proc.ProcessName -notlike 'python*'){ $proc=$null }
}
if($Action -eq 'stop'){
    if($proc){
        Set-Content $flag 'stop' -Encoding ascii
        if(!$proc.WaitForExit(60000)){throw 'Server is still stopping'}
    }
    return
}
if($Action -in @('upgrade','init-auth','init-tenants') -and $proc){throw 'Stop the service before configuring it'}
if($Action -eq 'start' -and $proc){
    Invoke-RestMethod 'http://127.0.0.1:5175/api/health'
    return
}
$env:PYTHONIOENCODING="utf-8"
$env:PYTHONDONTWRITEBYTECODE="1"
$env:OMP_NUM_THREADS="2"
foreach($line in (Get-Content .env)){
    if($line -match '^(MYSQL_USER|MYSQL_DATABASE|MYSQL_PASSWORD|LOCAL_PG_URL)=(.+)$'){
        [Environment]::SetEnvironmentVariable($matches[1],$matches[2],"Process")
    }
}
$env:DATABASE_URL=$env:LOCAL_PG_URL
if(!$env:DATABASE_URL -or !$env:MYSQL_PASSWORD){throw 'Database configuration missing'}
$env:KNOWLEDGE_DB_MODE="dual"
$env:MYSQL_HOST="127.0.0.1"
$env:MYSQL_PORT="53307"
$env:UPLOAD_DIRECTORY=Join-Path $PSScriptRoot 'backend\data\uploads'
$env:CONTEXTUAL_ENABLED="false"
$env:EMBEDDING_REVISION="1"
if($Action -in @('init-auth','init-tenants','new-tenant')){
    if($Action -ne 'new-tenant'){
    Push-Location frontend
    try {
        & npm.cmd run build
        if($LASTEXITCODE){throw 'Cannot build login interface'}
    } finally {
        Pop-Location
    }
    }
    $env:KNOWLEDGE_AUTH_MODE='jwt'
}elseif($Action -eq 'upgrade' -or (Get-Content $modelFile) -eq 'v4'){
    $env:EMBEDDING_PROVIDER='dashscope'
    $env:EMBEDDING_BASE_URL='https://dashscope.aliyuncs.com/compatible-mode/v1'
    $env:EMBEDDING_MODEL='text-embedding-v4'
    $env:EMBEDDING_DIMENSION='1024'
    $projectKey=$null
    foreach($line in (Get-Content -LiteralPath .env)){
        if($line -match '^\s*DASHSCOPE_API_KEY\s*=\s*(.*)$'){
            $projectKey=$matches[1].Trim().Trim('"').Trim("'")
        }
    }
    if($projectKey){
        $env:DASHSCOPE_API_KEY=$projectKey
    }elseif(!$env:DASHSCOPE_API_KEY){
        $env:DASHSCOPE_API_KEY=[Environment]::GetEnvironmentVariable('DASHSCOPE_API_KEY','User')
    }
    if(!$env:DASHSCOPE_API_KEY -and $Action -ne 'check'){throw 'DASHSCOPE_API_KEY required'}
}else{
    $env:EMBEDDING_PROVIDER='local-minilm'
    $env:EMBEDDING_MODEL='all-MiniLM-L6-v2'
    $env:EMBEDDING_DIMENSION='384'
}
$compose=@('-f','docker-compose.yml','-f','docker-compose.dual.yml','-f','docker-compose.local-db.yml')
docker compose @compose start --wait postgres mysql
if($LASTEXITCODE){throw 'Cannot start database containers'}
Set-Location backend
$keyFile=Join-Path $run 'auth.key'
if($Action -eq 'init-auth' -and !(Test-Path $keyFile)){
    $secret = & $python -c "import secrets; print(secrets.token_urlsafe(48))"
    if ($LASTEXITCODE -or !$secret) {throw 'Cannot generate JWT secret'}
    New-Item -Path $keyFile -ItemType File | Out-Null
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent().Name
    icacls $keyFile /inheritance:r /grant:r "${identity}:(F)" | Out-Null
    if($LASTEXITCODE){throw 'Cannot protect JWT secret'}
    Set-Content -LiteralPath $keyFile -Value $secret -Encoding ascii
}
if(Test-Path $keyFile){
    $env:KNOWLEDGE_AUTH_MODE='jwt'
    $env:KNOWLEDGE_JWT_SECRET=Get-Content -LiteralPath $keyFile -Raw
    $env:KNOWLEDGE_JWT_SECRET=$env:KNOWLEDGE_JWT_SECRET.Trim()
}
if($Action -eq 'init-auth'){
    & $python -m knowledge.accounts
    if($LASTEXITCODE){throw 'Administrator setup incomplete'}
    return
}
$readerFile=Join-Path $run 'tenant-reader.key'
if($Action -eq 'init-tenants' -and !(Test-Path $readerFile)){
    if(!(Test-Path $keyFile)){throw 'Run init-auth first'}
    $readerSecret = & $python -c "import secrets; print(secrets.token_urlsafe(48))"
    if ($LASTEXITCODE -or !$readerSecret) {throw 'Cannot generate reader password'}
    New-Item -Path $readerFile -ItemType File | Out-Null
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent().Name
    icacls $readerFile /inheritance:r /grant:r "${identity}:(F)" | Out-Null
    if($LASTEXITCODE){throw 'Cannot protect reader password'}
    Set-Content -LiteralPath $readerFile -Value $readerSecret -Encoding ascii
}
if(Test-Path $readerFile){
    $env:KNOWLEDGE_TENANCY='on'
    $env:KB_READER_PASSWORD=(Get-Content -LiteralPath $readerFile -Raw).Trim()
}
if($Action -in @('init-tenants','new-tenant')){
    if(!(Test-Path $readerFile)){throw 'Run init-tenants first'}
    $command = if($Action -eq 'init-tenants'){'setup'}else{'create'}
    & $python -m knowledge.tenancy $command
    if($LASTEXITCODE){throw 'Tenant setup incomplete'}
    return
}
if($Action -eq 'upgrade'){
    & $python -W ignore -m knowledge.dual_admin repair
    if($LASTEXITCODE){throw 'Upgrade incomplete. Check published batches before restarting.'}
}
if($Action -in @('check','upgrade')){
    & $python -W ignore -m knowledge.dual_admin check
    if($LASTEXITCODE){throw 'Reconciliation failed'}
    if($Action -eq 'upgrade'){Set-Content $modelFile 'v4' -Encoding ascii}
    return
}
Set-Content $flag 'run' -Encoding ascii
$proc=Start-Process -FilePath $python -ArgumentList '-W','ignore','serve_dual.py' -WorkingDirectory (Get-Location).Path -WindowStyle Hidden -RedirectStandardOutput "$run\dual.out" -RedirectStandardError "$run\dual.err" -PassThru
Set-Content $pidFile $proc.Id
for($i=0;$i -lt 100;$i++){
    Start-Sleep 1
    if($proc.HasExited){throw 'Local server exited. See .runtime\dual.err'}
    try{
        $result=Invoke-RestMethod 'http://127.0.0.1:5175/api/health' -TimeoutSec 3
        if($result.status -eq 'ok'){$result;return}
    }catch{}
}
throw 'Health check timed out'
