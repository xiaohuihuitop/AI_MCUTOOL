"""AI:使用指定 CMSIS-DAP 探针烧录主 Flash、读内存，或同步观察 RTT 和全局变量。"""
import argparse
import codecs
from pathlib import Path
import sys
import time

from elftools.elf.elffile import ELFFile
from elftools.common.exceptions import ELFError
from intelhex import IntelHex, IntelHexError
from pyocd.core import exceptions
from pyocd.core.helpers import ConnectHelper
from pyocd.core.target import Target
from pyocd.debug.rtt import RTTControlBlock
from pyocd.flash.loader import FlashLoader


def number(text):
    """AI:解析十进制或 0x 数值。@param text 参数文本。@return 非负整数。"""
    value = int(text, 0)
    if value < 0:
        raise argparse.ArgumentTypeError("不能为负数")
    return value


def load_image(path, boot):
    """AI:解析主 Flash 镜像，写入前验证所有区段。
    @param path BIN、HEX、ELF 或 AXF 文件。@param boot 芯片包的启动 Flash 区域。
    @return 按物理地址排列的 (地址, 数据) 列表。
    """
    if not boot or not boot.is_flash:
        raise ValueError("芯片包缺少主 Flash 配置")
    kind = path.suffix.lower()
    if kind == ".bin":
        parts = [(boot.start, path.read_bytes())]
    elif kind == ".hex":
        image = IntelHex(str(path))
        parts = [(start, bytes(image.tobinarray(start=start, end=end-1))) for start, end in image.segments()]
    elif kind in (".elf", ".axf"):
        with path.open("rb") as stream:
            elf = ELFFile(stream)
            if elf["e_machine"] != "EM_ARM" or elf.elfclass != 32 or not elf.little_endian:
                raise ValueError("请提供 32 位小端 ARM 镜像")
            parts = sorted((segment["p_paddr"], segment.data()) for segment in elf.iter_segments()
                           if segment["p_type"] == "PT_LOAD" and segment["p_filesz"])
    else:
        raise ValueError("需要 .bin、.hex、.elf 或 .axf 文件")
    if not parts or parts[0][0] != boot.start:
        raise ValueError("只支持从主 Flash 起始地址加载的完整应用")
    end = boot.start
    for address, data in parts:
        if not data or address < end or not boot.contains_range(address, length=len(data)):
            raise ValueError(f"空区段、区段重叠或超出主 Flash，地址 0x{address:08X}")
        end = address + len(data)
    return parts


def verify_image(target, parts):
    """AI:按区段核对板上程序，避免用错误版本的符号地址读写 RTT。
    @param target 目标设备。@param parts 主 Flash 镜像区段。@return 无，任何差异都终止操作。
    """
    for address, data in parts:
        if bytes(target.read_memory_block8(address, len(data))) != data:
            raise RuntimeError(f"主 Flash 0x{address:08X} 起的内容与所选文件不一致")


def program(session, path):
    """AI:按扇区烧录并逐字节回读，校验通过后软件复位。
    @param session 已核对的 pyOCD 会话。@param path 镜像路径。@return 无。
    """
    target = session.target
    parts = load_image(path, target.memory_map.get_boot_memory())
    loader = FlashLoader(session, chip_erase="sector", smart_flash=False,
                         trust_crc=False, keep_unwritten=True, progress=lambda _: None)
    for address, data in parts:
        loader.add_data(address, data)
    # AI:清除旧程序启用的 SysTick 等中断，防止擦除时从 RAM 烧录算法跳回已擦除的向量表。
    target.reset_and_halt(Target.ResetType.SYSRESETREQ)
    if not target.is_halted():
        raise RuntimeError("未能在软件复位后暂停内核，未开始擦写")
    loader.commit()
    verify_image(target, parts)
    target.reset_and_halt(Target.ResetType.SYSRESETREQ)
    target.resume()
    time.sleep(0.05)
    if not target.is_running():
        raise RuntimeError("写入校验完成，但软件复位后内核未运行")
    print(f"已写入并回读校验 {sum(len(data) for _, data in parts)} 字节，内核运行中", file=sys.stderr)


def symbols(path, names):
    """AI:从程序符号表查找静态地址，排除未定义、缺失或同名对象。
    @param path 带符号的 ELF/AXF。@param names 要解析的名称。@return 名称到地址、字节数的映射。
    """
    found = {}
    with path.open("rb") as stream:
        elf = ELFFile(stream)
        table = elf.get_section_by_name(".symtab")
        if table is None:
            raise ValueError("缺少符号表，请使用未去除符号的 ELF 或 AXF")
        for name in names:
            matches = [s for s in table.get_symbol_by_name(name) or []
                       if s["st_info"]["type"] == "STT_OBJECT" and s["st_shndx"] != "SHN_UNDEF"]
            if len(matches) != 1:
                raise ValueError(f"{name} 匹配到 {len(matches)} 个对象，需要唯一静态地址")
            found[name] = (matches[0]["st_value"], matches[0]["st_size"])
    return found


def check_range(target, address, length, ram_only=False):
    """AI:限制访问范围，避免意外读取有副作用的外设寄存器。
    @param target 目标设备。@param address 起始地址。@param length 字节数。
    @param ram_only 仅允许 RAM。@return 无，范围不合法时抛出异常。
    """
    region = target.memory_map.get_region_for_address(address)
    if (not region or not (region.is_ram or (region.is_flash and not ram_only))
            or length <= 0 or not region.contains_range(address, length=length)):
        raise ValueError(f"0x{address:08X} 起 {length} 字节不在允许的存储区域内")


def read_memory(target, address, length):
    """AI:打印十六进制内存内容。@param target 目标设备。@param address 起始地址。@param length 字节数。@return 无。"""
    check_range(target, address, length)
    for start in range(0, length, 1024):
        data = bytes(target.read_memory_block8(address + start, min(1024, length - start)))
        for offset in range(0, len(data), 16):
            print(f"0x{address+start+offset:08X}  {data[offset:offset+16].hex(' ')}")


def open_rtt(target, descriptor, channel):
    """AI:检查 ELF 指定的 RTT 控制块，打开指定的上行通道。
    @param target 目标设备。@param descriptor 控制块地址和大小。@param channel 上行通道编号。
    @return pyOCD 上行通道，读取时会推进目标 RAM 中的读指针。
    """
    base, size = descriptor
    check_range(target, base, size, ram_only=True)
    if size < 48 or bytes(target.read_memory_block8(base, 11)) != b"SEGGER RTT\0":
        raise ValueError("目标没有初始化 RTT，或所选 ELF 与运行程序不一致")
    # AI:32 位 RTT 头部和每个通道描述符均为 24 字节，先校验数量和缓冲区再允许写回读指针。
    up, down = target.read_memory_block32(base + 16, 2)
    if channel >= up or (1 + up + down) * 24 > size:
        raise ValueError("RTT 通道不存在或控制块无效")
    address, length = target.read_memory_block32(base + 24 * (1 + channel) + 4, 2)
    check_range(target, address, length, ram_only=True)
    block = RTTControlBlock.from_target(target, address=base)
    block.start()
    return block.up_channels[channel]


def watch_symbols(target, args):
    """AI:在烧录或监听前检查观察请求。@param target 目标设备。@param args 命令选项。
    @return 变量和 RTT 的地址表，未请求观察时为空。
    """
    if args.action == "read" or not (args.var or args.rtt):
        return {}
    elf = args.image if args.action == "flash" else args.elf
    names = list(args.var)
    if args.rtt:
        names.append("_SEGGER_RTT")
    objects = symbols(elf, names)
    for name in args.var:
        address, size = objects[name]
        check_range(target, address, size)
        if size not in (1, 2, 4, 8):
            raise ValueError(f"{name} 宽度为 {size} 字节，请用 read 查看内存")
    if args.rtt:
        check_range(target, *objects["_SEGGER_RTT"], ram_only=True)
    return objects


def watch(target, objects, args):
    """AI:在同一调试连接中轮询日志与变量，避免两个客户端争用探针。
    @param target 目标设备。@param objects 观察对象的地址表。@param args 观察选项。@return 无。
    """
    channel = open_rtt(target, objects["_SEGGER_RTT"], args.channel) if args.rtt else None
    decoder = codecs.getincrementaldecoder("utf-8")(errors="backslashreplace")
    start = next_read = time.monotonic()
    while not args.seconds or time.monotonic() - start < args.seconds:
        if channel is not None:
            data = channel.read()
            if data:
                print(decoder.decode(data), end="", flush=True)
        now = time.monotonic()
        if now >= next_read:
            for name in args.var:
                address, size = objects[name]
                data = bytes(target.read_memory_block8(address, size))
                value = int.from_bytes(data, "little")
                print(f"[{now-start:.3f}s] {name} @0x{address:08X} = 0x{value:0{size*2}X} ({value})",
                      file=sys.stderr, flush=True)
            next_read = now + args.interval_ms / 1000
        time.sleep(0.01 if channel is not None else min(0.1, args.interval_ms / 1000))


def main():
    """AI:验证指定探针身份并只执行选定的操作。@return 正常完成返回 0。"""
    parser = argparse.ArgumentParser(description="CMSIS-DAP 主 Flash、内存与 RTT")
    parser.add_argument("--probe", required=True, help="完整探针序列号")
    parser.add_argument("--pack", required=True, type=Path, help="芯片支持包目录或 .pack")
    parser.add_argument("--target", required=True, help="pyOCD 目标名，例如 py32f030x8")
    parser.add_argument("--hz", type=number, default=20000000, help="SWD 时钟上限，默认 20000000 Hz")
    commands = parser.add_subparsers(dest="action", required=True)
    flash = commands.add_parser("flash", help="写入并校验主 Flash")
    flash.add_argument("image", type=Path)
    read = commands.add_parser("read", help="读 RAM 或 Flash")
    read.add_argument("address", type=number)
    read.add_argument("length", type=number)
    stream = commands.add_parser("watch", help="实时观察 RTT 或变量，Ctrl+C 结束")
    stream.add_argument("elf", type=Path)
    for command in (stream, flash):
        command.add_argument("--rtt", action="store_true", help="读取 RTT 上行日志")
        command.add_argument("--channel", type=number, default=0)
        command.add_argument("--var", action="append", default=[], help="观察变量名，可重复")
        command.add_argument("--seconds", type=number, default=0, help="监听秒数，0 表示持续监听")
        command.add_argument("--interval-ms", type=number, default=500, help="变量读取间隔")
    args = parser.parse_args()
    if not 1000 <= args.hz <= 20000000:
        parser.error("本原型允许的时钟请求范围为 1000～20000000 Hz")
    if args.action != "read":
        if not args.interval_ms:
            parser.error("采样间隔必须大于 0")
        if args.action == "watch" and not (args.rtt or args.var):
            parser.error("请指定 --rtt 或至少一个 --var")
        if args.action == "flash" and (args.rtt or args.var):
            if args.image.suffix.lower() not in (".elf", ".axf"):
                parser.error("烧录后直接观察需要 ELF 或 AXF 文件")
    options = {"pack": str(args.pack.resolve(strict=True)), "target_override": args.target,
               "frequency": args.hz, "auto_unlock": False, "connect_mode": "attach",
               "reset_type": "sysresetreq", "resume_on_disconnect": False, "no_config": True}
    session = ConnectHelper.session_with_chosen_probe(blocking=False, unique_id=args.probe,
                                                      auto_open=False, options=options)
    if not session or session.probe.unique_id != args.probe:
        raise ValueError("找不到指定探针，请核对完整序列号")
    with session:
        session.open()
        target = session.target
        objects = watch_symbols(target, args)
        if args.action == "flash":
            program(session, args.image)
        elif args.action == "read":
            read_memory(target, args.address, args.length)
        else:
            verify_image(target, load_image(args.elf, target.memory_map.get_boot_memory()))
        if objects:
            watch(target, objects, args)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, RuntimeError, ELFError, IntelHexError, exceptions.Error) as error:
        sys.exit(str(error))
