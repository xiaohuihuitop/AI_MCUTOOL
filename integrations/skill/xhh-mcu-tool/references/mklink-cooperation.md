# MKLink 调试线反向供电

仅接 GND、CLK 和 DIO、未接 VCC 时，MKLink 仍可能通过调试线使被测设备带电。软件断开调试、关闭自动扫描或重启下载器都不能代替**关闭即时供电**。以下步骤已在 MKLink V3.8.4 验证，适合主板由 MCU TOOL 独立供电的接法。

## 调试前

1. 用 `python -m mklink probes list` 核对本次下载器及其命令口。区分下载器命令口、工具板端口和外部电源端口。先核实 VCC 接线，避免两路电源同时给主板供电。
2. 先通过 MCU TOOL 给被测设备上电并确认电压正常。需要开启 MKLink 即时供电时，使用已确认适合该板的调试电平。实测使用 3.3 V 档，不修改启动设置。
3. 通过 MKLink 共享接口执行调试。以下 MKLink 操作均在已授权的设备和电压范围内执行。

## 断电重启

1. 停止本次调试采集，确认没有烧录任务或其他人正在使用，执行 **MKLink** 的 `disconnect()`。这一步只释放连接。工具板的主供电此时仍开着。
2. 在 MKLink 桌面版“配置 → 后台设置 → 即时供电”点“关闭供电”，或用下方命令执行 `set_power_off`。回读下载器输出，核对 `voltage_mv` 接近零。若输出状态不明，先读回核实，不重复写入。
3. 若工具板开了 UART TX，先禁用并确认。关充电、关 MCU TOOL 主供电，再关闭本次使用的外部电源。各步确认完成。
4. 在 MCU TOOL 看 `battery_v`，它测的是工具板通往主板的供电端。普通复测约 **30 秒**后比对断电前后的有效读数，电压明显下降即可继续，不等归零。仍稳定在较高电压时，检查下载器输出、其他带电信号和充电通路。若需确认芯片确实重新上电，再查复位标志。

台架实测仅断开调试时，主板端长期约 2.57 V。另关即时供电后，下载器回读 0～1 mV，主板端在 30 秒时约 0.60 V，60 秒时约 0.31 V。两个测点不同，示例数值不作其他产品的固定门槛。

## 在电脑上调用

已安装 MKLink Python 共享运行环境时可用下列 PowerShell 命令。`$probePort` 取本次核实的命令口。每条命令单独执行。关闭命令在断开调试后重新附着共享接口，最后的 `close()` 只退出本次会话。

```powershell
python -B -c "import sys; from mklink import connect_shared; d=connect_shared(port=sys.argv[1]); print(d.call('set_power_off', {'confirm_user':True})); d.close()" $probePort
python -B -m mklink power-read --port $probePort --json
```

下一轮先给主板上电。已确认调试电平时，按本轮授权的 `$millivolts` 开启即时供电并回读。该版本即时档位为 1800、3300、5000 mV，启动配置的 3000 mV 不能直接用于即时命令。5 V 有独立耐压和授权要求，不在以下示例内。

```powershell
python -B -c "import sys; from mklink import connect_shared; d=connect_shared(port=sys.argv[1]); print(d.call('set_power_on', {'voltage_mv':int(sys.argv[2]), 'confirm_user':True})); d.close()" $probePort $millivolts
python -B -m mklink power-read --port $probePort --json
```
