# RIDEN RD6018 可调电源

MCU TOOL 的 `power_select` 只切换供电通路。电源调压、限流、输出开关由本技能的 [scripts/rd_power.py](../scripts/rd_power.py) 执行。脚本通过电脑上的电源串口直连 RD6018，无需安装 MKLink 或启动桌面后台。仅支持型号码 6018x，其他 RIDEN 型号需单独核对。

## 独立运行

使用 Python 3.11。项目开发环境按仓库依赖安装。单独使用技能脚本时，在运行脚本的同一 Python 环境安装这两个包即可。

```powershell
python -m pip install pyserial==3.5 pymodbus==3.13.0
```

每次命令独占电源串口，结束后自动释放。端口被占用时先核对占用程序，不抢占或自动切换端口。关闭脚本不会关掉 `set --enable` 已开启的输出，结束测试时要执行 `off`。

## 找到本次电源

从被测项目目录运行。PowerShell 中把 `$skillDir` 设为本次加载的 `xhh-mcu-tool` 目录，`$port` 取本次核实属于 RIDEN 的串口。默认通信参数为 Modbus RTU、115200、8N1、从站地址 1，按设备实际设置使用 `--baud` 和 `--slave`。

```powershell
$rd = Join-Path $skillDir 'scripts/rd_power.py'
python -B -m serial.tools.list_ports -v
python -B $rd --port $port status
```

- 端口号会变化。CH340 只说明有串口转换芯片，不能据此确定设备。结合实际接线核对候选，不能向无关串口轮发命令。
- 从 `identified` 核对型号和序列号，从 `status` 核对当前输出、实际电压和保护状态。将本次确认的序列号作为 `$serial`，不保存设备清单。身份不明、设备不匹配或已有输出用途不明时停止写入。
- 电压 `$volts` 和限流 `$amps` 取本次负载允许且已授权的数值。普通功能测试优先用受保护的外部电源，充电验证改用真实电池。不要向外部电源通路送入充电电流。

## 单步操作

下列命令按需要**分别**执行。写操作必须使用本次序列号和不重名的日志路径。把 `$runDir` 指向本轮测试目录，每次写操作前执行 `$log = Join-Path $runDir ("rd-" + [guid]::NewGuid().ToString() + ".jsonl")`。相对路径按当前工作目录解析。旧命令中选择共享后台的 `--probe`、`--project-root` 已移除。

| 用途 | PowerShell 命令 |
| --- | --- |
| 设置并开启 | `python -B $rd --port $port --serial $serial --log $log set --voltage $volts --current $amps --enable` |
| 调压、调限流，保持目前的输出开关状态 | `python -B $rd --port $port --serial $serial --log $log set --voltage $volts --current $amps` |
| 回读实际状态 | `python -B $rd --port $port --serial $serial status` |
| 关闭电源输出 | `python -B $rd --port $port --serial $serial --log $log off` |
| 有限步进，到期自动关断 | `python -B $rd --port $port --serial $serial --log $log ramp --voltage $volts --current $amps --voltage-step $stepV --current-step $stepA --steps $steps --interval $seconds` |

电压单位 V，电流单位 A，设定步进 0.01。使用 `ramp` 前确认输出已关闭，起点、终点、步长及间隔均适合本次测试。电压和限流步长各自默认为 -0.01。**只调电压时显式传 `--current-step 0`，只调限流时传 `--voltage-step 0`。** 该命令会自行开启输出，结束或异常时尝试关断。

## 与工具板配合

1. 首次接通前，确认充电与主供电通路均关闭。先设定电源并开启，核对 `output=1`、`protection=0`、电压设定和限流值。**开机初次回读可能仍在升压**，再读 `status`，确认实际 `voltage` 稳定在目标附近、无异常限流后，才接通外部通路。
2. 通过 MCU TOOL 执行 `power_select(source="external", request_id=…)`，按入口说明确认任务完成，再看工具板的 `battery_v` 和 `battery_i`。电源自身读数与板端读数分开核对。持续限流或电流异常时先关闭供电排查，不自动提高限流。
3. 收尾时，若接着 MKLink，先执行 [MKLink 断电操作](mklink-cooperation.md)。关闭充电和主供电通路，执行电源 `off` 并核对 `output=0`。普通复测约 30 秒后检查板端电压是否明显下降，不要求归零。

脚本写一次后等待 0.3 秒回读，未确认时最多再读 3 次。写入无应答也先核对结果，不重复写。若返回 `output_off_unconfirmed`，关断尚未确认，需要检查实际电源状态。
