"""AI:离线核对被测设备的主 Flash 镜像。解析过程不打开探针。"""
from dataclasses import dataclass
import hashlib
from io import BytesIO, StringIO
import os
from pathlib import Path
import struct

from .errors import ToolError


FLASH_START = 0x08000000  # AI:当前开放的型号都从主 Flash 向量表启动。
RAM_START = 0x20000000
MAX_FILE_SIZE = 8 * 1024 * 1024  # AI:带调试信息的 AXF 可能远大于实际烧录量。
CLOCKS = (100_000, 200_000, 1_000_000, 2_000_000, 5_000_000, 10_000_000, 15_000_000, 20_000_000)
PY_PACK = "Puya/PY32F0xx_DFP/1.2.0"
ST_PACK = "Keil/STM32F1xx_DFP/2.1.0"


@dataclass(frozen=True)
class Profile:
    """AI:仅开放核过主 Flash 和 RAM 的型号，不用烧录算法覆盖范围推断芯片容量。"""
    name: str
    flash_kib: int
    ram_kib: int
    pack: str
    algorithm: str
    core: int

    @property
    def levels_mv(self) -> tuple[int, ...]:
        """AI:按系列约束标称调试档位，普冉低压版另需核对完整料号。@return 允许选择的毫伏数。"""
        return (1800, 3300, 5000) if self.pack == PY_PACK else (3300,)

    @property
    def pack_dir(self) -> Path:
        """AI:定位受信的本机 Keil 包目录，网页不能传入文件路径。@return 指定版本目录。"""
        return Path(os.environ.get("MCUTOOL_PACK_ROOT", "D:/Application/MDK/install/ARM/PACK")) / self.pack

    def available(self) -> bool:
        """AI:只检查安装文件是否齐备。@return 是否具有所选算法和描述文件。"""
        vendor, family, _ = self.pack.split("/")
        return (self.pack_dir / f"{vendor}.{family}.pdsc").is_file() and (self.pack_dir / self.algorithm).is_file()

    def contains_ram(self, address: int, size: int) -> bool:
        """AI:只允许访问型号已知 RAM。@param address 起点。@param size 正字节数。@return 整段是否在界内。"""
        return size > 0 and RAM_START <= address and address + size <= RAM_START + self.ram_kib * 1024


PROFILES = {
    p.name: p for p in (
        *(Profile(f"PY32F030x{suffix}", size, size // 8, PY_PACK, f"CMSIS/Flash/PY32F0xx_{size}.FLM", 0xC60)
          for suffix, size in ((4, 16), (6, 32), (7, 48), (8, 64))),
        *(Profile(f"STM32F103{suffix}", size, 20, ST_PACK, "Flash/STM32F10x_128.FLM", 0xC23)
          for suffix, size in (("C8", 64), ("CB", 128), ("R8", 64), ("RB", 128))),
    )
}


def profile_for(name: str) -> Profile:
    """AI:精确匹配容量组。@param name 工作台中的型号。@return 核准的存储边界及算法。"""
    if not isinstance(name, str) or name not in PROFILES:
        raise ToolError("INVALID_TARGET", "请选择列表中的准确芯片型号和容量")
    return PROFILES[name]


@dataclass(frozen=True)
class Image:
    """AI:确认前后共用同一份不可变区段，不凭路径重新打开文件。"""
    profile: Profile
    name: str
    sha256: str
    parts: tuple[tuple[int, bytes], ...]

    def summary(self) -> dict:
        """AI:为确认页生成地址与指纹。@return 不含程序字节的摘要，末地址为闭区间。"""
        address, data = self.parts[-1]
        return {"target": self.profile.name, "filename": self.name, "sha256": self.sha256,
                "size": sum(len(part) for _, part in self.parts), "segments": len(self.parts),
                "start": self.parts[0][0], "end": address + len(data) - 1}


def _segments(suffix: str, raw: bytes, capacity: int) -> list[tuple[int, bytes]]:
    """AI:只取有实际数据的加载区。@param suffix 小写扩展名。@param raw 原文件。@param capacity 主存容量。@return 地址和字节列表。"""
    if suffix == ".bin":
        return [(FLASH_START, raw)]
    if suffix == ".hex":
        from intelhex import IntelHex
        # AI:在 IntelHex 建立逐字节索引前限制数据量，防止小容量目标对应的异常文件耗尽内存。
        stream = StringIO(raw.decode("ascii"), newline=None)
        total, ended = 0, False
        for line in stream:
            line = line.rstrip("\n")
            if ended or not line.startswith(":") or not 11 <= len(line) <= 521:
                raise ValueError("HEX 记录格式有误")
            if line[7:9] == "00":
                total += int(line[1:3], 16)
                if total > capacity:
                    raise ToolError("INVALID_IMAGE", "HEX 有效字节数超过所选芯片的主 Flash")
            if line[7:9] == "01":
                if line.upper() != ":00000001FF":
                    raise ValueError("HEX 结束记录无效")
                ended = True
        if not ended:
            raise ValueError("HEX 结束记录不完整")
        stream.seek(0)
        image = IntelHex(stream)
        return [(start, bytes(image.tobinarray(start=start, end=end-1))) for start, end in image.segments()]
    if suffix in (".elf", ".axf"):
        from elftools.elf.elffile import ELFFile
        elf = ELFFile(BytesIO(raw))
        if (elf.elfclass != 32 or not elf.little_endian or elf["e_machine"] != "EM_ARM"
                or elf["e_type"] != "ET_EXEC" or not 1 <= elf.num_segments() <= 256):
            raise ValueError("需要 32 位小端 ARM 可执行文件")
        parts = []
        for segment in elf.iter_segments():
            if segment["p_type"] != "PT_LOAD" or not segment["p_filesz"]:
                continue
            offset, length = segment["p_offset"], segment["p_filesz"]
            if length > capacity or length > segment["p_memsz"] or offset + length > len(raw):
                raise ValueError("加载区大小无效")
            parts.append((segment["p_paddr"], raw[offset:offset+length]))
        return sorted(parts)
    raise ToolError("INVALID_IMAGE", "只接受 BIN、HEX、ELF 或 AXF 文件")


def inspect_image(target: str, filename: str, raw: bytes) -> Image:
    """AI:在接触设备前检查所有区段和向量表。
    @param target 精确型号。@param filename 文件名，不接受路径。@param raw 文件内容。
    @return 绑定型号和原文件摘要的主 Flash 镜像。
    """
    profile = profile_for(target)
    if (not filename or len(filename) > 180 or any(c in "/\\:" or not c.isprintable() for c in filename)
            or not 0 < len(raw) <= MAX_FILE_SIZE):
        raise ToolError("INVALID_IMAGE", "请选择非空文件，文件名不能包含路径，大小上限 8 MiB")
    try:
        parts = _segments(Path(filename).suffix.lower(), raw, profile.flash_kib * 1024)
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError("INVALID_IMAGE", "文件格式或校验错误，请检查 HEX 记录或 32 位小端 ARM 可执行文件") from exc
    if not parts or parts[0][0] != FLASH_START or len(parts) > 1024:
        raise ToolError("INVALID_IMAGE", "需要从 0x08000000 开始的完整应用，最多 1024 段")
    end = FLASH_START
    for address, data in parts:
        if not data or address < end or address + len(data) > FLASH_START + profile.flash_kib * 1024:
            raise ToolError("INVALID_IMAGE", f"0x{address:08X} 区段重叠或超出所选芯片的主 Flash")
        end = address + len(data)
    if len(parts[0][1]) < 8:
        raise ToolError("INVALID_IMAGE", "起始区段缺少完整的初始栈指针和复位向量")
    stack, reset = struct.unpack_from("<II", parts[0][1])
    # AI:初始栈顶可以等于 RAM 末端下一地址；复位向量最低位必须标明 Thumb 指令。
    entry = reset & ~1
    if stack % 4 or not profile.contains_ram(stack-4, 4):
        raise ToolError("INVALID_IMAGE", "初始栈指针与所选芯片 RAM 不匹配，请核对工程型号")
    # AI:开头两个字保存栈顶与复位向量本身，不能把这些数值当成程序入口。
    if (not reset & 1 or entry < FLASH_START + 8
            or not any(address <= entry and entry + 2 <= address + len(data) for address, data in parts)):
        raise ToolError("INVALID_IMAGE", "复位向量未指向镜像中的有效指令")
    return Image(profile, filename, hashlib.sha256(raw).hexdigest(), tuple(parts))
