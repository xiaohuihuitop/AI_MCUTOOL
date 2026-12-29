"""AI:仅在专用工作线程加载 pyOCD，使用同一工具板的 USB 或无线调试通道。"""
from contextlib import closing, contextmanager
from functools import lru_cache
import os
import time

import libusb_package
import pyocd
from pyocd.core.session import Session
from pyocd.core.target import Target
from pyocd.flash.loader import FlashLoader
from pyocd.probe.cmsis_dap_probe import CMSISDAPProbe
from pyocd.probe.pydapaccess.dap_access_cmsis_dap import DAPAccessCMSISDAP
from pyocd.probe.pydapaccess.interface.pyusb_v2_backend import PyUSBv2
from pyocd.target import TARGET
from pyocd.target.pack.cmsis_pack import CmsisPack
from pyocd.target.pack.pack_target import PackTargets

from .errors import ToolError
from .target_image import FLASH_START, RAM_START, Image, Profile


class _ToolSession(Session):
    """AI:本机后台仅使用界面确认的配置，不从程序启动目录执行用户脚本。"""

    def find_user_file(self, option_name, filename_list):
        """AI:pyOCD 的 no_config 不控制用户脚本。@param option_name 配置名。@param filename_list 文件名列表。@return 禁止自动载入脚本。"""
        if option_name == "user_script":
            return None
        return super().find_user_file(option_name, filename_list)


class _ToolProbe(CMSISDAPProbe):
    """AI:A3.4 是独立探针，被测设备型号只能来自操作者。"""

    def create_associated_board(self):
        """AI:不临时打开 USB 探测板载目标，避免首包错误被忽略后再次打开。@return 无板载目标，按指定芯片包建立会话。"""
        return None


def select_interface(interfaces, serial: str):
    """AI:只接受完整且唯一的本板序列号。@param interfaces v2 接口列表。@param serial 控制口确认的身份。@return 对应接口。"""
    matches = [interface for interface in interfaces if serial and interface.serial_number == serial]
    if len(matches) != 1:
        raise ToolError("PROBE_MISMATCH", f"找到 {len(matches)} 个匹配本板的调试接口，请检查 USB、WinUSB 驱动及探针序列号")
    return matches[0]


def check_environment(profile: Profile) -> dict:
    """AI:不枚举设备，只加载本地运行库和选定的芯片支持包。@param profile 所选型号。@return 已加载的算法和运行库版本。"""
    with closing(_ToolSession(None, auto_open=False, no_config=True, project_dir=os.getcwd())):
        load_profile(profile)
    return {"target": profile.name, "pack": profile.pack, "algorithm": profile.algorithm, "pyocd": pyocd.__version__}


@lru_cache(maxsize=8)
def load_profile(profile: Profile) -> str:
    """AI:注册指定支持包中的唯一器件，禁止改用管理器缓存或同名内置算法。@param profile 选定型号。@return pyOCD 目标名。"""
    name = profile.name.lower()
    if not libusb_package.get_library_path() or libusb_package.get_libusb1_backend() is None:
        raise ToolError("USB_LIBRARY_MISSING", "无法加载随程序提供的 USB 运行库，请检查安装文件")
    if not profile.available():
        raise ToolError("PACK_MISSING", f"未安装完整的芯片包 {profile.pack}，请在 Keil 中安装后再试")
    if name in TARGET:
        raise ToolError("PACK_CONFLICT", "同名芯片算法已被其他来源注册，未打开探针")
    pack = CmsisPack(str(profile.pack_dir.resolve()))
    devices = [device for device in pack.devices if device.part_number == profile.name]
    if len(devices) != 1:
        raise ToolError("PACK_MISMATCH", "无法在芯片包中唯一确定所选型号")
    memory = devices[0].memory_map
    boot = memory.get_boot_memory()
    ram = memory.get_region_for_address(RAM_START)
    if (not boot or not boot.is_flash or boot.start != FLASH_START or boot.length != profile.flash_kib * 1024
            or not boot.flm or not ram or not ram.is_ram or ram.start != RAM_START or ram.length != profile.ram_kib * 1024):
        raise ToolError("PACK_MISMATCH", "芯片包中主 Flash、算法或 RAM 与所选型号不符")
    PackTargets.populate_device(devices[0])
    if name not in TARGET:
        raise ToolError("PACK_MISMATCH", "芯片包无法加载所选算法")
    return name


def check_target(target, profile: Profile) -> None:
    """AI:停核前核对可读的内核和设备标志，型号后缀仍须人工确认。@param target 目标连接。@param profile 所选型号。@return 无。"""
    if target.is_locked():
        raise ToolError("TARGET_LOCKED", "目标存在读保护，未解锁或擦除")
    if (target.read32(0xE000ED00) >> 4) & 0xFFF != profile.core:
        raise ToolError("TARGET_MISMATCH", "目标内核与所选型号不符，请检查接线和芯片")
    if profile.name.startswith("STM32F103"):
        # AI:RM0008 的中容量器件共用系列标识，另读出厂 Flash 容量。
        if target.read32(0xE0042000) & 0xFFF != 0x410 or target.read16(0x1FFFF7E0) != profile.flash_kib:
            raise ToolError("TARGET_MISMATCH", "目标系列或 Flash 容量与所选 STM32 不符")
    elif target.read32(0x40015800) != 0x60001000:
        # AI:PY32F030 的这组标志只用来排除不符器件，不推断封装或实际容量。
        raise ToolError("TARGET_MISMATCH", "调试标志与已知 PY32F030 不符，未执行操作")


@contextmanager
def open_probe(profile: Profile, serial: str, frequency: int, *, wifi=None):
    """AI:只建立所选探针的附着会话，不自动解锁、复位或变速。
    @param profile 型号。@param serial 工具板序列号。@param frequency 时钟上限，单位 Hz。
    @param wifi 已绑定当前设备的无线通道，USB 连接不传。
    @return 上下文内已核对的 pyOCD 会话。
    """
    options = {"no_config": True, "project_dir": os.getcwd(), "auto_unlock": False, "connect_mode": "attach",
               "reset_type": "sysresetreq", "resume_on_disconnect": False, "frequency": frequency,
               "debug.traceback": False, "cache.enable_memory": False, "dap_protocol": "swd"}
    # AI:枚举前也明确禁用启动目录的工程配置。
    with closing(_ToolSession(None, auto_open=False, options=options)):
        name = load_profile(profile)
        if wifi is not None:
            if wifi.serial_number != serial:
                raise ToolError("PROBE_MISMATCH", "无线调试接口与已连接工具板不匹配")
            interface = wifi
        else:
            interface = select_interface(PyUSBv2.get_all_connected_interfaces(), serial)
        probe = _ToolProbe(DAPAccessCMSISDAP(None, interface=interface))
        try:
            with _ToolSession(probe, auto_open=False, options=options, target_override=name) as session:
                session.open()
                check_target(session.target, profile)
                yield session
        finally:
            # AI:首包握手出错时会话尚未标为打开，仍须释放本次占用的接口。
            if not interface.closed:
                interface.close()


def program(session, image: Image, report, loader_factory=FlashLoader) -> dict:
    """AI:使用扇区算法写入，逐段回读一致后才启动。
    @param session 已核对的调试会话。@param image 不可变镜像。@param report 阶段和百分比回调。
    @param loader_factory 主 Flash 加载器。@return 实际校验字节数和运行状态。
    """
    target = session.target
    boot = target.memory_map.get_boot_memory()
    if (not boot or not boot.is_flash or not boot.flash or boot.start != FLASH_START
            or boot.length != image.profile.flash_kib * 1024):
        raise ToolError("PACK_MISMATCH", "当前会话的主 Flash 范围或算法不符")
    loader = loader_factory(session, chip_erase="sector", smart_flash=False, trust_crc=False,
                            keep_unwritten=True, progress=lambda ratio: report("writing", int(100 * ratio)))
    for address, data in image.parts:
        loader.add_data(address, data)
    # AI:先清除旧程序的中断环境，避免擦除期间从 RAM 算法跳回已擦除的向量表。
    report("halting", 0)
    target.reset_and_halt(Target.ResetType.SYSRESETREQ)
    if not target.is_halted():
        raise ToolError("TARGET_HALT", "软件复位后内核未暂停，尚未擦写")
    report("writing", 0)
    loader.commit()
    report("verifying", 0)
    total, verified = image.summary()["size"], 0
    for address, data in image.parts:
        for offset in range(0, len(data), 4096):
            chunk = data[offset:offset+4096]
            actual = bytes(target.read_memory_block8(address+offset, len(chunk)))
            if actual != chunk:
                index = next((i for i, (a, b) in enumerate(zip(actual, chunk)) if a != b), min(len(actual), len(chunk)))
                raise ToolError("VERIFY_FAILED", f"已执行写入，0x{address+offset+index:08X} 回读不一致，未启动程序")
            verified += len(chunk)
            report("verifying", 100 * verified // total)
    report("starting", 0)
    target.reset_and_halt(Target.ResetType.SYSRESETREQ)
    if not target.is_halted():
        raise ToolError("TARGET_START", "回读校验已通过，未确认复位后的内核状态")
    target.resume()
    time.sleep(0.05)
    # AI:程序可能已经执行等待中断指令；只报告内核快照，不能推断应用逻辑正常。
    state = target.get_state()
    if state not in (Target.State.RUNNING, Target.State.SLEEPING):
        reason = {Target.State.LOCKUP: "内核锁死", Target.State.HALTED: "内核仍暂停", Target.State.RESET: "仍在复位"}
        raise ToolError("TARGET_START", "回读校验已通过，"+reason.get(state, "未确认目标程序运行"))
    return {"verified_bytes": verified, "running": state == Target.State.RUNNING, "core_state": state.name.lower()}
