# ESP32-S3 独立 CMSIS-DAP v2 验证板

本原型把独立 ESP32-S3 开发板用作 CMSIS-DAP v2 探针，已用 3.3 V 的 PY32F030K28U6 验证。可通过 Keil 下载、调试，也可用 [swd.py](swd.py) 烧录、读内存、查看变量和接收 RTT 日志。

**不能刷到现有 MCU TOOL 工具板。** GPIO4、5、6 在正式板上用于驱动按键。原型没有工具通信、供电控制、VTREF 检测或电平转换。

## 直接使用

在本目录打开 PowerShell。使用已装好依赖的 Python 3.11 环境，首次配置可执行 `py -m pip install -r requirements.txt`。Keil 和本脚本分时使用同一个 USB 调试接口。先退出 Keil 的调试会话并关闭探针设置窗口。只读和观察命令不主动复位或暂停目标。以下示例沿用本机实测板和普冉支持包，换板时按 `py -m pyocd list --probes` 的结果填写完整序列号。

```powershell
$probe = @('--probe', '744DBD79F58C', '--target', 'py32f030x8',
           '--pack', 'D:\Application\MDK\install\ARM\PACK\Puya\PY32F0xx_DFP\1.2.0',
           '--hz', '20000000')
py swd.py @probe read 0x20000000 32
```

在本原型中，请求 15 MHz 或 20 MHz 会选中高速路径。20 MHz 为主机要求的上限。实测连续时钟约 13.3 MHz，包含换向与间隔的块操作平均约 11.5 MHz。普通档使用周期计数延时。更换目标和线缆后应重新验证，脚本不会自动降速或切换探针。

### 观察 Keil 工程

将 `$elf` 设置为当前已烧录程序对应的 AXF 或 ELF 文件。工具先对比主 Flash 内容，再从符号表查地址，输出原始十六进制和无符号十进制。支持有固定地址、名称唯一、宽度为 1、2、4、8 字节的全局或静态对象。寄存器局部变量、被优化掉的对象、结构体成员表达式和浮点类型解释不在本版范围。多变量顺序采样，宽数据在目标运行时可能被分次更新。

```powershell
$elf = 'D:\你的工程\Output\Debug\Project.axf'
py swd.py @probe watch $elf --var SystemCoreClock --var uwTick --seconds 5
```

### 烧录并接收 RTT

目标程序需要初始化 [SEGGER RTT](https://kb.segger.com/RTT) 并写入上行通道。普通串口打印不会自动出现在 SWD 上。烧录命令会覆盖目标程序。以下为 PY32F030x8 测试板专用例程，使用 Arm GNU 工具链编译，首次构建下载并校验[固定版本 RTT](https://github.com/SEGGERMicro/RTT/tree/9106eaa39babe53e00994d7828c1afb29390cdc1)。仅构建不会写入设备。

```powershell
pwsh -NoProfile -File examples/py32f030_rtt/build.ps1
$demo = 'examples/py32f030_rtt/build/rtt.elf'
py swd.py @probe flash $demo --rtt --var counter --var skipped --seconds 60
```

已运行示例时可以重新连接，无需再次烧录。

```powershell
py swd.py @probe watch $demo --rtt --var counter --var skipped
```

- 烧录支持从主 Flash 起始地址开始的 BIN、HEX、ELF、AXF。使用支持包的扇区算法，执行软件复位并暂停、写入、逐段回读及复位启动。禁用自动解锁，拒绝包含选项区的镜像。请先核实目标型号和程序。探针序列号只标识 S3。
- 日志写到标准输出，变量和烧录状态写到标准错误。默认读上行通道 0，`--channel` 可指定其他已初始化通道。`--interval-ms` 控制变量采样间隔，默认 500 毫秒。不传 `--seconds` 时用 Ctrl+C 退出观察。
- RTT 通过 SWD 读取 RAM 并推进读指针。示例每约 100 毫秒发一行，`counter` 为消息序号，`skipped` 为缓冲已满时跳过的累计条数。无人监听时缓冲区可能填满。对启动日志敏感时，优先使用同一会话烧录并监听。

## 先单独检查探针

1. 核对 ESP32-S3 开发板型号、Flash 规格和 USB 接线。电脑需要连接到 GPIO19/20 对应的原生 USB 数据口。USB 转串口芯片不能传输本原型的 CMSIS-DAP 数据。
2. 保持 PY32 未连接。确认开发板原程序是否需要备份，确认端口和写入授权后才烧录。仅构建不会写板。在 ESP-IDF 5.4.4 环境中从本目录运行：

   ```powershell
   idf.py build
   ```

   默认使用本机 Keil 的 ARM.CMSIS 5.8.0。其他安装位置用 `idf.py -DDAP_ROOT=实际的CMSIS/DAP/Firmware目录 build` 指定。
   首次写入需要本目录构建产生的引导程序、分区表和应用，按 `build/flash_args` 配置。不要用正式工具的升级或烧录脚本。
3. 正常启动后预期出现 WinUSB 设备 `MCU TOOL S3 CMSIS-DAP`（试验 VID:PID 为 `303A:4020`），原生口不再提供串口。再次下载需按开发板说明进入 ROM 下载模式。
4. 在 Keil 的 Options for Target → Debug → CMSIS-DAP Debugger → Settings 核对探针名称及序列号。此时尚未连接目标，看不到目标内核属正常情况。

## 再验证目标

先查明 PY32F030 完整料号及板上电源选择，分别确认调试口供电与复位上拉均为 3.3 V。
若有板载调试器，按该板原理图断开其 SWD 和复位驱动。两板断电接线，各自供电，只共地，不互接 3V3 或 5V。
本原型无掉电隔离，不在一侧断电时驱动另一侧，不用于休眠电流测试。

| ESP32-S3 开发板 | PY32F030 调试口 |
| --- | --- |
| GPIO4 | SWDIO |
| GPIO5 | SWCLK |
| GPIO6 | NRST，需目标板支持外部复位并有上拉 |
| GND | GND |

1. 检查开发板这三根 GPIO 均无其他驱动，使用短线。Keil 选择 SW 模式，先用 100 kHz 或更低可选档，查看 SW 设备 ID。此步不下载程序。
2. 只有获准覆盖目标程序后，按完整料号选择 Puya 设备和对应容量的主 Flash 算法，使用已核实的测试工程下载、校验。不要选择选项字节或 OTP。
3. 验证复位运行、断点、单步、变量读取和重复下载。记录两板型号、Keil 版本、时钟档位、下载耗时与失败次数。设置的时钟不是实测频率。

## 构建与验证边界

- Arm 的 DAP.c、SW_DP.c 来自本机 CMSIS 包。构建目录中的 DAP.h 使用 S3 周期计数器实现普通档延时。DAP.c 的请求计数按 [Arm 新版源码](https://github.com/ARM-software/CMSIS-DAP/blob/main/Firmware/Source/DAP.c) 在传输前递减，避免无应答后错过下一条命令。SW_DP.c 在高速档使用 [S3 移位实现](main/swd_fast.h)。未修改 Keil 安装。
- 已完成 ESP-IDF 构建以及模拟 GPIO 的连接、换向、复位、无应答后断开和异常包检查。
- 在项目根目录使用带 pytest 和上述原型依赖的环境执行 `py -m pytest -q tests/firmware/check_s3_dap.py`，离线检查镜像、复位、回读和 RTT 环形缓冲区。物理层速度、时钟和换向需要对应的实板验证。

## 高速版实测

本节对应应用镜像 SHA256 `59DDA568690DFDB66240FAB6BB080BDDF0C90BEC54C857FE2260DDC9613ACB57`，下方早期记录仅供对照。测试板为立创 ESP32-S3 和 PY32F030K28U6，未加入宽电压转换电路。

### SWD 时钟及数据

S3 运行于 240 MHz。专用 GPIO 与 USB 任务固定在同一核，高速数据段由硬件循环定时，指令放在 IRAM。高速测试中，传输间隔只留 8 个空闲时钟仍偶发读错，12 个时钟完成四次回读。高速版最少发 16 个低数据空闲时钟，保留主机要求的更长间隔。该间隔与收到 WAIT 后的等待额度分别处理。

| 项目 | 实测结果 |
| --- | --- |
| 主机请求 20 MHz，连续时钟 | 由时间戳差分估算约 13.31 MHz |
| 512 组主 Flash 读取 | 片上计数 507995 个 SWCLK 上升沿，操作期间平均 11.46 MHz |
| 512 组调试访问端口地址寄存器写入 | 片上计数 476160 个 SWCLK 上升沿，操作期间平均 11.57 MHz |
| 15 MHz、20 MHz 两档全片读回 | 各 50 次，均与 65536 字节备份一致，每次中位约 0.304 秒，约 211 KiB/s |
| 低速复测 | 200 kHz、1 MHz、5 MHz、10 MHz 请求各回读一次，内容一致 |

计数使用临时测量版的 PCNT 监听 S3 的 GPIO5，按上升沿总数除以对应 DAP 命令执行期间的 CPU 周期总时长，包含协议、换向和空闲时间，排除 USB 包间隔。RMT 试采存在漏计，未采用它计算速率。移除测量接口后，核对了高速函数指令序列，在交付固件上用相邻 7 次带时间戳的读取复核。比较 16 和 240 个空闲时钟两组，6 个间隔增加 1344 个时钟，32 包耗时中位数差约 101 微秒。没有外部示波器测量目标端波形。时钟频率、有效读回速率和包含擦除的烧录耗时是不同指标。

### 烧录、RTT 和变量

- 使用 pyOCD 0.44.1 和 Puya.PY32F0xx_DFP 1.2.0，请求 20 MHz。第一次从运行中的 GPIO_Toggle 直接暂停后烧录时，其 SysTick 中断跳入已擦除的 Flash，导致异常。改成先 SYSRESETREQ 并停核后重新验证，已能从该程序切换到 RTT 示例并完成校验。
- 示例 1416 字节，运行时在 60 秒内接收 600 条连续日志，120 次变量采样与日志序号一致，监听期间 `skipped` 为 0。单独验证了监听中断后缓冲写满的跳过计数。示例用芯片 HSI 配置计算 SysTick 重装载值。
- 使用原工程 AXF 读取 `SystemCoreClock` 和 `uwTick`，核对到 8 MHz 和持续递增的计时值。错选符号文件时停止。另以 Keil 命令行复测原工程下载，返回 `Verify OK`。测试结束时原程序已恢复，主 Flash 与备份一致，选项寄存器为 `0x0000BEAA`。未用 Keil 界面验证高速档。

## 2026-12-15 探针实测

- 立创 ESP32-S3 开发板，实测 8 MB 四线 Flash、8 MB PSRAM。使用 ESP-IDF 5.4.4 编译，板载 CH340K 写入并通过哈希校验。最终应用镜像 SHA256：`0A9CE7F0AF2F6E98624622DAF6CE3E201C08C4BE3013E89A584C7F1958F7FA19`。
- Windows 首次识别名称但报代码 28。将 MS OS 2.0 的 WinUSB 兼容标识与接口 GUID 改为设备级声明后，Windows 自动绑定 WinUSB，设备问题代码为 0。
- 本机 Keil MDK 5.35 自带的 `CMSIS_DAP.dll` 成功枚举并读出 `MCU TOOL S3 CMSIS-DAP`，序列号与本板出厂地址一致，协议版本 2.1.0。通过 WinUSB 连续读取 1000 次 DAP_Info，返回值均符合预期。
- 用户用另一台烧录器清除 PY32F030 程序后，通过本探针以 100 kHz 设置连接 SWD，未拉低 NRST。读到 DPIDR `0x0BC11477`、CPUID `0x410CC601`（Cortex-M0+），连续 100 次读取 CPUID 一致。自 `0x08000000` 起的 1024 字节均为 `0xFF`，不代表已检查整个 Flash。
- 只读识别时，选项寄存器的 `NRST_MODE` 位为 0（复位输入）。

## 2026-12-15 PY32F030K28U6 烧录与调试

- 目标为 PY32F030x8，64 KB Flash、8 KB RAM。pyOCD 0.44.1 使用 Puya.PY32F0xx_DFP 1.2.0 的主 Flash 算法，通过 S3 探针以 100 kHz 设置连接，未用硬件复位。写入前首个 4 KB 扇区全为 `0xFF`。
- 写入 92 字节的 Cortex-M0+ 计数程序，只操作 SRAM，不驱动外设。读回首个 4 KB 扇区，前 92 字节与镜像逐字节相同，余下均为 `0xFF`。镜像 SHA256：`4ef77e42744aef5796d5b3e72d4f085c11a5fea131ee29da5cdd9107d6775c90`。选项寄存器写入前后均为 `0x0000BEAA`。
- 使用 SYSRESETREQ 软件复位，停在 `0x08000040`。硬件断点命中 `0x0800004A`，移除断点后单步执行加法，R1 从 0 变成 1；再单步执行存储，`0x20000004` 从 0 变成 1。恢复运行后计数从 59702 增至 233740。
- 另用 Keil MDK 5.35 自带的 `CMSIS_DAP.dll`，通过 `CMSIS_DAP_Commands` 读到 CPUID `0x410CC601`、复位向量 `0x08000041`、SRAM 标识 `0x53335059` 和变化的计数值。以上烧录、断点和单步由 pyOCD 完成，尚未在 Keil 界面中直接下载和调试。未验证更高时钟、重复烧录稳定性或电平转换。

## 2026-12-16 Keil 1 MHz 下载复测

- 用 PY32F030K28U6 的 GPIO_Toggle 工程副本和相同的 Project.axf 执行 `UV4.exe -f Project.uvprojx -j0 -o download.log`。修复前报 `Erase Failed! Cannot access Memory (@ 0xe000edf0, Read, Acc Size: 4 Byte)`。此测试会覆盖目标程序，仅用于允许写入的测试板。
- Keil 设置 1 MHz，允许 100 次 WAIT 重试。擦除期间读取内核状态得到 WAIT，原探针约 1.6 ms 就耗尽重试。仅在收到 WAIT 且仍有重试时，为前 100 次重试各留出 80 微秒，不改时钟档位及次数。实测同一状态读取约 3 ms 成功。
- 移除诊断记录，重新编译并写入 S3 后，Keil 命令行连续 5 次返回码 0，均有 `Erase Done`、`Programming Done`、`Verify OK`。pyOCD 独立读回主 Flash，1656 字节程序与原 HEX 一致，其余均为擦除值，内核运行中，选项寄存器仍为 `0x0000BEAA`。1 MHz 是主机请求值，不是示波器实测值。
- 本次 S3 应用镜像 SHA256：`C9B5E818E30E918EADAFDBFF610736B6C626BFF5AE4B47FDF03126BC1EB78A4E`。

## 连续忙的等待余量和高速档位

参考[开源探针等待机制调研](开源探针等待机制调研.md)。本版取代上述固定 80 微秒间隔。仅当目标应答 WAIT 且上位机允许重试时，按[等待策略](main/swd_wait.h)安排时间。前两次立即重试，随后逐渐增大间隔，扣除 SWD 传输已经消耗的时间。正常响应不加延时，未改变时钟或主机允许的重试次数。

- 单笔持续忙、额度充足时，主机给 64～150 次重试，最后一次安排在首个 WAIT 后约 100 毫秒。低于 64 次时只使用前面相应次数的时刻，高于 150 次后继续执行主机允许的重试，不再增加延时。
- 同一 USB 包所有传输合计最多主动延时 100 毫秒，前面的操作用掉一部分后，后面的可用额度随之减少。线上传输、系统调度和主机自行设定的超时另计。此数值不保证整包在 100 毫秒内返回。
- [主机模拟测试](../../../tests/firmware/swd_wait_test.c)覆盖每个 64～150 次配置，含短忙、长期忙、计时器回绕和整包累计限制。从仓库根目录用 `gcc -std=c11 -O2 -Wall -Wextra -Werror -Ifirmware/prototypes/s3_dap/main tests/firmware/swd_wait_test.c -o docs/temp/swd_wait_test.exe` 编译，运行 `docs/temp/swd_wait_test.exe`。
- 用本次生成的 Arm DAP.c 和模拟 SWD 应答复测，100 次配置下 3、40、90 毫秒的忙应答分别在约 3.009、40.024、90.056 毫秒成功。持续忙会返回 WAIT，故障和校验错误不触发忙重试。单笔、成块、组合命令和零重试均已检查。

实板使用 ESP32-S3 和 PY32F030K28U6，WinUSB 直接发 CMSIS-DAP 命令。每档读取调试端口 ID 673 次，全部正确。以下为更新后的只读结果，未进行高速擦写或其他型号实板验证。

| 主机时钟上限 | 估算空闲时钟 | 回读 64 KiB Flash 耗时 |
| --- | --- | --- |
| 200 kHz | 0.197 MHz | 4.462 秒 |
| 1 MHz | 0.930 MHz | 1.178 秒 |
| 2 MHz | 1.737 MHz | 0.766 秒 |
| 5 MHz | 3.627 MHz | 0.515 秒 |
| 10 MHz | 5.714 MHz | 0.438、0.433 秒 |
| 20 MHz | 7.956 MHz | 0.427、0.397 秒 |

每包连续读 7 次 ID，以 S3 的 1 MHz 时间戳比较首末读之间的耗时。分别设置 0、128 和 240 个空闲时钟，每组取 32 包的中位数。用多出的 1440 个空闲时钟除以 240 组和 0 组的耗时差。该估算仅反映空闲段平均速度，引脚高低电平宽度和换向时序需用示波器确认。

8 次主 Flash 回读与更新前的基准一致。S3 应用镜像 SHA256 为 `D014DC41F20CC84966A1F675BE77AE4FB5C5D20CCDC0D1C4093DCB3FF1CCEE11`。
