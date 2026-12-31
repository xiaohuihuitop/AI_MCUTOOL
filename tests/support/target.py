"""AI:共享后台及浏览器测试专用的 A3.4 对端，始终使用内存，不连接物理探针。"""
import struct
from types import SimpleNamespace

from pyocd.core.target import Target as CoreTarget

from tests.support.device import TestDevice


BASE = 0x20000000
APP = bytes.fromhex("00200020 09000008 fee70000")


class ProbeTarget:
    """AI:记录被测内核操作，允许注入停核失败或回读差异。"""

    def __init__(self):
        """AI:构建与 PY32F030x8 同容量的存储区域。@return 无。"""
        self.calls = []
        self.content = APP
        self.halted = True
        self.memory_map = SimpleNamespace(get_boot_memory=lambda: SimpleNamespace(
            is_flash=True, start=0x08000000, length=65536, flash=object()))

    def read32(self, address):
        """AI:返回已知内核与系列标志。@param address 标识地址。@return 32 位数值。"""
        return {0xe000ed00: 0x410cc601, 0x40015800: 0x60001000}[address]

    def is_locked(self):
        """AI:未开启读保护。@return 否。"""
        return False

    def reset_and_halt(self, kind):
        """AI:记录软件复位。@param kind 复位方式。@return 无。"""
        assert kind == CoreTarget.ResetType.SYSRESETREQ
        self.calls.append("reset")

    def is_halted(self):
        """AI:返回注入的停核结果。@return 是否已停核。"""
        return self.halted

    def read_memory_block8(self, address, size):
        """AI:模拟回读。@param address Flash 地址。@param size 长度。@return 注入的数据。"""
        self.calls.append(("read", address, size))
        return self.content

    def resume(self):
        """AI:记录允许运行。@return 无。"""
        self.calls.append("resume")

    def get_state(self):
        """AI:模拟运行状态。@return 启动后观察到的内核状态。"""
        return CoreTarget.State.RUNNING


class Loader:
    """AI:模拟烧录器，断言没有整片擦除或跳过写入。"""

    def __init__(self, session, **options):
        """AI:核对算法选项。@param session 调试会话。@param options 烧录参数。@return 无。"""
        assert options["chip_erase"] == "sector" and options["keep_unwritten"]
        assert not options["smart_flash"] and not options["trust_crc"]
        self.calls = session.target.calls

    def add_data(self, address, data):
        """AI:记录目标区段。@param address 物理地址。@param data 程序数据。@return 无。"""
        self.calls.append(("load", address, data))

    def commit(self):
        """AI:记录一次实际写入。@return 无。"""
        self.calls.append("write")


class Ram:
    """AI:带访问记录的 8 KiB 被测设备 RAM。"""

    def __init__(self):
        """AI:构造通道 1 有跨界字节的控制块。@return 无。"""
        self.data = bytearray(8192)
        self.writes = []
        struct.pack_into("<16sII", self.data, 0x100, b"SEGGER RTT", 2, 1)
        struct.pack_into("<6I", self.data, 0x130, 0, BASE+0x800, 8, 2, 6, 0)
        self.data[0x800:0x808] = b"CD....AB"

    def read_memory_block8(self, address, length):
        """AI:范围外读取会使测试失败。@param address 地址。@param length 长度。@return 指定原始字节。"""
        assert BASE <= address < address + length <= BASE + len(self.data)
        return self.data[address-BASE:address-BASE+length]

    def write32(self, address, value):
        """AI:模拟目标 RAM 更新。@param address 地址。@param value 新读偏移。@return 无。"""
        self.writes.append((address, value))
        struct.pack_into("<I", self.data, address-BASE, value)

    def flush(self):
        """AI:立即写入的模拟存储无需刷新。@return 无。"""


class A34(TestDevice):
    """AI:只在测试注入声明新能力的对端。"""

    def __init__(self):
        """AI:调试口默认关闭，独立修订号从零开始。@return 无。"""
        super().__init__()
        self.device_id = "MCUTOOL-ABCDEF123456"
        self.dap_link, self.dap_step = "", 0
        self.state["measurement"] = {"ina228_ready": True, "ads1115_ready": True, "hardware_accuracy_verified": False}
        self.state["swd"] = {"voltage_mv": 0, "supply": False, "ready": False, "target": "",
                             "dap_active": False, "can_enable": True, "revision": 0}

    def execute(self, method, params, controller):
        """AI:实现测试用能力声明和调试口开关。@param method 命令。@param params 参数。@param controller 控制者。@return 模拟回执。"""
        if method == "device.info":
            info = super().execute(method, params, controller)
            info["hardware_revision"] = "A3.4"
            info["measurement"] = {"sample_rate_hz": 10, "battery_sensor": "INA228", "shunt_ohms": 0.02}
            info["capabilities"].extend(["swd.configure", "cmsis-dap.v2", "swd.dap"])
            info["swd"] = {"serial": "ABCDEF123456", "clocks_hz": [100000, 1000000],
                           "levels_mv": [1800, 3300, 5000], "vcc_supported": True}
            return info
        if method == "swd.configure":
            swd = self.state["swd"]
            assert not swd["dap_active"]
            self.state["revision"] += 1
            enabled = params["voltage_mv"] != 0
            swd.update(voltage_mv=params["voltage_mv"], supply=params["supply"], target=params["target"], revision=swd["revision"]+1,
                       ready=enabled, can_enable=not enabled)
            return swd
        if method == "swd.dap":
            swd = self.state["swd"]
            assert self.owner == controller and swd["ready"]
            assert params["device_id"] == self.device_id and params["swd_revision"] == swd["revision"]
            if params["op"] == "open":
                assert not swd["dap_active"] and not params["frames"]
                self.dap_link, self.dap_step = params["link"], 0
                swd["dap_active"] = True
            assert swd["dap_active"] and params["link"] == self.dap_link and params["step"] == self.dap_step
            self.dap_step += 1
            if params["op"] == "close":
                assert not params["frames"]
                swd["dap_active"] = False
            if params["op"] == "transfer":
                assert params["frames"] == ["00f0"]
                return {**params, "frames":["000101"]}
            return params
        return super().execute(method, params, controller)


class Target(ProbeTarget, Ram):
    """AI:提供同一程序和 RTT 内存。"""

    def __init__(self):
        """AI:初始化虚拟探针，允许记录会话关闭。@return 无。"""
        ProbeTarget.__init__(self)
        Ram.__init__(self)
        self.closed = False

    def read_memory_block8(self, address, size):
        """AI:按范围路由到 RAM 或主 Flash。@param address 起点。@param size 长度。@return 原始字节。"""
        if address >= 0x20000000:
            return Ram.read_memory_block8(self, address, size)
        return ProbeTarget.read_memory_block8(self, address, size)
