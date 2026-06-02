# PowerShell Script to Install Smart Shelter Edge Gateway as a Windows Service using NSSM.
# Run this script as Administrator.

$ServiceName = "SmartShelterGateway"
$ProjectDir = "d:\Shelter\v2\modbus"
$AppScript = "$ProjectDir\src\app.py"
$Arguments = "$AppScript poll"
$NssmDir = "$ProjectDir\deploy\nssm"
$NssmPath = "$NssmDir\nssm.exe"

# 1. Kiểm tra quyền Administrator
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Error "Please run this script as Administrator!"
    Exit
}

# 2. Tải NSSM nếu chưa có sẵn
if (-not (Test-Path $NssmPath)) {
    Write-Host "NSSM not found. Downloading NSSM..." -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path $NssmDir | Out-Null
    
    $ZipPath = "$NssmDir\nssm.zip"
    $Url = "https://nssm.cc/release/nssm-2.24.zip"
    
    Invoke-WebRequest -Uri $Url -OutFile $ZipPath
    
    Write-Host "Extracting NSSM..." -ForegroundColor Cyan
    Expand-Archive -Path $ZipPath -DestinationPath "$NssmDir\temp" -Force
    
    # NSSM có sẵn bản 32-bit và 64-bit. Lấy bản 64-bit
    Copy-Item "$NssmDir\temp\nssm-2.24\win64\nssm.exe" -Destination $NssmPath -Force
    
    # Dọn dẹp file tạm
    Remove-Item "$NssmDir\temp" -Recurse -Force
    Remove-Item $ZipPath -Force
    Write-Host "NSSM downloaded and extracted to $NssmPath" -ForegroundColor Green
}

# 3. Dừng và gỡ dịch vụ cũ nếu tồn tại
$serviceExists = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($serviceExists) {
    Write-Host "Stopping existing service: $ServiceName..." -ForegroundColor Yellow
    Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
    
    Write-Host "Removing existing service..." -ForegroundColor Yellow
    Start-Process -FilePath $NssmPath -ArgumentList "remove $ServiceName confirm" -Wait -NoNewWindow
}

# 4. Tìm đường dẫn file chạy python.exe
$PythonExe = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
if (-not $PythonExe) {
    $PythonExe = "python" # Fallback nếu không có biến môi trường trực tiếp
}

Write-Host "Python executable found at: $PythonExe" -ForegroundColor Cyan
Write-Host "Installing Windows Service: $ServiceName..." -ForegroundColor Cyan

# 5. Đăng ký dịch vụ mới bằng NSSM
Start-Process -FilePath $NssmPath -ArgumentList "install $ServiceName `"$PythonExe`" `"$Arguments`"" -Wait -NoNewWindow
Start-Process -FilePath $NssmPath -ArgumentList "set $ServiceName AppDirectory `"$ProjectDir`"" -Wait -NoNewWindow

# Cấu hình log đầu ra cho dịch vụ
$LogDir = "$ProjectDir\logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
Start-Process -FilePath $NssmPath -ArgumentList "set $ServiceName AppStdout `"$LogDir\service-stdout.log`"" -Wait -NoNewWindow
Start-Process -FilePath $NssmPath -ArgumentList "set $ServiceName AppStderr `"$LogDir\service-stderr.log`"" -Wait -NoNewWindow

# Thiết lập chế độ tự động khởi chạy cùng Windows và tự phục hồi khi lỗi
Start-Process -FilePath $NssmPath -ArgumentList "set $ServiceName Start SERVICE_AUTO_START" -Wait -NoNewWindow
Start-Process -FilePath $NssmPath -ArgumentList "set $ServiceName AppExit Default Restart" -Wait -NoNewWindow

# 6. Khởi động dịch vụ
Write-Host "Starting Windows Service..." -ForegroundColor Cyan
Start-Service -Name $ServiceName

$status = (Get-Service -Name $ServiceName).Status
if ($status -eq "Running") {
    Write-Host "Successfully installed and started $ServiceName as Windows Service!" -ForegroundColor Green
} else {
    Write-Error "Service installed but status is $status. Check logs at $LogDir\service-stderr.log for details."
}
