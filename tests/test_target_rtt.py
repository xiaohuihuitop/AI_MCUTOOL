"""AI:用可观测的目标 RAM 核对 RTT 地址、环形读取和唯一允许的写回。"""
import struct
import pytest

from mcutool.errors import ToolError
from mcutool.target_image import profile_for
from mcutool.target_rtt import RttReader
from tests.support.target import Ram


BASE = 0x20000000
PROFILE = profile_for("PY32F030x8")


def test_auto_finds_one_control_block_then_reads_wrapped_data_once():
    """AI:自动搜索不消费数据，读完只写本通道的读偏移。@return 无。"""
    target = Ram()
    reader = RttReader(target, PROFILE, channel=1, address=None)
    assert reader.address == BASE + 0x100
    assert not target.writes
    assert reader.read() == b"ABCD"
    assert reader.read() == b""
    assert target.writes == [(BASE + 0x140, 2)]


def test_fixed_address_never_searches_another_control_block():
    """AI:指定地址错误或自动搜索多解都应停止。@return 无。"""
    target = Ram()
    with pytest.raises(ToolError):
        RttReader(target, PROFILE, channel=1, address=BASE)
    target.data[0x200:0x260] = target.data[0x100:0x160]
    with pytest.raises(ToolError, match="多个"):
        RttReader(target, PROFILE, channel=1, address=None)
    assert not target.writes


@pytest.mark.parametrize("offset,value", [
    (0x100, 0), (0x110, 1), (0x114, 0xffffffff), (0x134, 0x40000000),
    (0x134, BASE+0x140), (0x138, 0), (0x13c, 8), (0x140, 10), (0x140, 0),
])
def test_damaged_or_replaced_buffer_never_advances_pointer(offset, value):
    """AI:目标重启、其他读者推进或描述符损坏后，不再写入旧地址。@param offset 篡改位置。@param value 测试值。@return 无。"""
    target = Ram()
    reader = RttReader(target, PROFILE, channel=1, address=BASE+0x100)
    struct.pack_into("<I", target.data, offset, value)
    with pytest.raises(ToolError):
        reader.read()
    assert not target.writes
