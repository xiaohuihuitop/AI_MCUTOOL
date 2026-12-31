# AI:仅构建示例，下载固定版本的 SEGGER RTT 源文件，校验通过后才解压使用。
$ErrorActionPreference = 'Stop'
$revision = '9106eaa39babe53e00994d7828c1afb29390cdc1'
$sha256 = '4E5280FAC975C0472DA29B87A2A5A43D037C0395E36218CD0F0D6F293A7B4C53'
Push-Location $PSScriptRoot
try {
    New-Item -ItemType Directory -Force -Path build | Out-Null
    $zip = "build/RTT-$revision.zip"
    $src = "build/RTT-$revision"
    if (-not (Test-Path -LiteralPath $zip)) {
        Invoke-WebRequest -UseBasicParsing -Uri "https://codeload.github.com/SEGGERMicro/RTT/zip/$revision" -OutFile $zip -TimeoutSec 45
    }
    if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $sha256) { throw 'SEGGER RTT 源码校验失败' }
    Expand-Archive -LiteralPath $zip -DestinationPath build -Force
    & arm-none-eabi-gcc -mcpu=cortex-m0plus -mthumb -Os -g -ffreestanding -nostartfiles `
        -ffunction-sections -fdata-sections '-Wl,--gc-sections,--build-id=none' `
        -T py32f030x8.ld "-I$src/RTT" "-I$src/Config" main.c "$src/RTT/SEGGER_RTT.c" -o build/rtt.elf
    if ($LASTEXITCODE -ne 0) { throw 'PY32 示例编译失败' }
    & arm-none-eabi-objcopy -O binary build/rtt.elf build/rtt.bin
    if ($LASTEXITCODE -ne 0) { throw 'PY32 示例导出失败' }
    & arm-none-eabi-size build/rtt.elf
    if ($LASTEXITCODE -ne 0) { throw 'PY32 示例容量检查失败' }
} finally { Pop-Location }
