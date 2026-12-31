"""AI:在线烧录使用的离线镜像检查，不连接 USB。"""
import hashlib
from io import StringIO
import struct

from intelhex import IntelHex
import pytest

from mcutool.errors import ToolError
from mcutool.target_image import inspect_image


APP = bytes.fromhex("00200020 09000008 fee70000")


def test_bin_has_fixed_address_and_exact_fingerprint():
    """AI:BIN 从所选型号主 Flash 开始，摘要覆盖实际文件。@return 无。"""
    image = inspect_image("PY32F030x8", "灯板.bin", APP)
    assert image.parts == ((0x08000000, APP),)
    assert image.summary()["sha256"] == hashlib.sha256(APP).hexdigest()
    assert image.summary()["size"] == 12
    assert image.summary()["end"] == 0x0800000b


def test_hex_preserves_gaps_and_rejects_option_region():
    """AI:不填充镜像空洞，也不接受夹带选项字节的 HEX。@return 无。"""
    data = IntelHex()
    data.puts(0x08000000, APP)
    data.puts(0x0800fffe, b"\x34\x56")
    text = StringIO()
    data.write_hex_file(text)
    image = inspect_image("PY32F030x8", "main.hex", text.getvalue().encode())
    assert image.parts == ((0x08000000, APP), (0x0800fffe, b"\x34\x56"))
    assert image.summary()["size"] == 14
    data.puts(0x1fff0e80, b"\x00")
    text = StringIO()
    data.write_hex_file(text)
    with pytest.raises(ToolError, match="主 Flash"):
        inspect_image("PY32F030x8", "main.hex", text.getvalue().encode())


@pytest.mark.parametrize("name,data", [
    ("a.bin", b""), ("a.bin", APP + bytes(65536)), ("a.bin", b"invalid content"),
    ("a.bin", APP[:4] + struct.pack("<I", 0x08000008) + APP[8:]),
    ("a.bin", APP[:4] + struct.pack("<I", 0x08000005) + APP[8:]),
    ("a.bin", APP[:4] + struct.pack("<I", 0x08003001) + APP[8:]),
    ("a.zip", APP), ("a.axf", APP), ("a.hex", b":040000050800000001\n"),
    ("a.elf", b"\x7fELF"+bytes(600)),
], ids=["empty", "overflow", "no-stack", "arm-mode", "vector-as-code", "missing-entry", "zip", "axf", "hex", "elf"])
def test_reject_malformed_image_before_opening_probe(name, data):
    """AI:格式、容量和向量无效时禁止提交。@param name 文件名。@param data 内容。@return 无。"""
    with pytest.raises(ToolError, match=".+"):
        inspect_image("PY32F030x8", name, data)


def elf_file(parts):
    """AI:构造最小 ARM 可执行文件，不依赖开发机工具链。@param parts 有序地址和数据。@return ELF 内容。"""
    header = struct.pack("<16sHHIIIIIHHHHHH", b"\x7fELF\x01\x01\x01", 2, 40, 1, 0x08000009,
                         52, 0, 0, 52, 32, len(parts), 40, 0, 0)
    offset = len(header) + 32*len(parts)
    segments = bytearray()
    data = bytearray()
    for address, part in parts:
        segments.extend(struct.pack("<8I", 1, offset+len(data), address, address, len(part), len(part), 5, 4))
        data.extend(part)
    return header + segments + data


@pytest.mark.parametrize("name", ["app.axf", "app.ELF"])
def test_arm_exec_uses_physical_segments_without_filling_holes(name):
    """AI:按照镜像物理地址解包，拒绝区段重叠、文件截断和非主 Flash。@param name 文件名。@return 无。"""
    parts = [(0x08000000, APP),(0x08000018,b"tail")]
    target = "PY32F030x8"
    assert inspect_image(target, name, elf_file(parts)).parts == tuple(parts)
    for raw in (elf_file(parts)[:-1], elf_file(parts+[(0x08000019,b"xx")]),
                elf_file(parts+[(0x1FFF0E80,b"option")]), elf_file([(0x08000010, APP)])):
        with pytest.raises(ToolError):
            inspect_image(target, name, raw)


def test_hex_rejects_data_after_end_record():
    """AI:不能静默忽略结束标记后的数据。@return 无。"""
    raw = b":020000040800F2\n:0C0000000020002009000008FEE70000BE\n:00000001FF\n:00000001FF\n"
    with pytest.raises(ToolError):
        inspect_image("PY32F030x8", "app.hex", raw)
