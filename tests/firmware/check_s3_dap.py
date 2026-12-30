"""AI:独立探针的离线测试，使用原型的 pyOCD 环境，不访问硬件。"""

import struct
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from intelhex import IntelHex
from pyocd.core.memory_map import FlashRegion, MemoryMap, RamRegion
from pyocd.core.target import Target

from firmware.prototypes.s3_dap import swd


FLASH = 0x08000000
RAM = 0x20000000


@pytest.fixture
def target():
    """AI:提供与 PY32F030x8 同容量的测试存储映射。@return 模拟目标。"""
    device = Mock()
    device.memory_map = MemoryMap(
        FlashRegion(start=FLASH, length=65536, is_boot_memory=True, blocksize=4096),
        RamRegion(start=RAM, length=8192),
    )
    return device


def test_flash_only_after_reset_and_halt(target, tmp_path, monkeypatch):
    """AI:断言擦写前已复位，回读一致后才启动。@param target 模拟目标。@param tmp_path 测试目录。
    @param monkeypatch 临时替换写入器。@return 无。
    """
    image = tmp_path / "app.bin"
    image.write_bytes(bytes(range(64)))
    target.is_halted.return_value = True
    target.is_running.return_value = True
    target.read_memory_block8.return_value = image.read_bytes()
    loader = Mock()
    monkeypatch.setattr(swd, "FlashLoader", loader)
    target.attach_mock(loader.return_value, "loader")
    swd.program(SimpleNamespace(target=target), image)
    assert loader.call_args.kwargs["chip_erase"] == "sector"
    assert loader.call_args.kwargs["keep_unwritten"]
    assert [call[0] for call in target.mock_calls] == [
        "loader.add_data", "reset_and_halt", "is_halted", "loader.commit",
        "read_memory_block8", "reset_and_halt", "resume", "is_running",
    ]
    target.reset_and_halt.assert_called_with(Target.ResetType.SYSRESETREQ)


def test_invalid_hex_never_touches_flash(target, tmp_path):
    """AI:拒绝夹带选项区数据的镜像。@param target 模拟目标。@param tmp_path 测试目录。@return 无。"""
    path = tmp_path / "bad.hex"
    IntelHex({FLASH: 0, 0x1FFF0E80: 0}).write_hex_file(str(path))
    with pytest.raises(ValueError, match="超出主 Flash"):
        swd.program(SimpleNamespace(target=target), path)
    target.reset_and_halt.assert_not_called()


def test_elf_mismatch_before_reading_symbols(target):
    """AI:地址正确但镜像不一致时终止。@param target 模拟目标。@return 无。"""
    target.read_memory_block8.return_value = [1, 2, 3]
    with pytest.raises(RuntimeError, match="不一致"):
        swd.verify_image(target, [(FLASH, bytes([1, 2, 4]))])
    target.write32.assert_not_called()


def test_rtt_wrap(target):
    """AI:验证环形日志跨尾部读取，只更新读指针。@param target 模拟目标。@return 无。"""
    memory = bytearray(128)
    memory[:10] = b"SEGGER RTT"
    struct.pack_into("<8I", memory, 16, 1, 0, 0, RAM + 64, 8, 2, 6, 0)
    memory[64:72] = b"CD....AB"
    target.read_memory_block8.side_effect = lambda a, n: list(memory[a-RAM:a-RAM+n])
    target.read_memory_block32.side_effect = lambda a, n: struct.unpack_from(f"<{n}I", memory, a-RAM)
    target.read32.side_effect = lambda a: struct.unpack_from("<I", memory, a-RAM)[0]
    channel = swd.open_rtt(target, (RAM, 48), 0)
    assert channel.read() == b"ABCD"
    target.write32.assert_called_once_with(RAM + 40, 2)


@pytest.mark.parametrize("ptr", [FLASH, RAM + 8191, 0x40000000])
def test_rtt_rejects_bad_buffer(target, ptr):
    """AI:无效指针不得消费日志。@param target 模拟目标。@param ptr 模拟缓冲区地址。@return 无。"""
    target.read_memory_block8.return_value = b"SEGGER RTT\0"
    target.read_memory_block32.side_effect = [[1, 0], [ptr, 64]]
    with pytest.raises(ValueError):
        swd.open_rtt(target, (RAM, 48), 0)
    target.write32.assert_not_called()
