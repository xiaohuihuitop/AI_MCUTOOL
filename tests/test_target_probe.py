"""AI:通过探针接口验证写入顺序，不触碰物理 USB。"""
from types import SimpleNamespace

import pytest
from pyocd.core.target import Target
from pyocd.core.exceptions import ProbeError
from pyocd.board.board import Board
from pyocd.probe.debug_probe import DebugProbe
from pyocd.probe.pydapaccess.interface.pyusb_v2_backend import PyUSBv2

from mcutool.errors import ToolError
from mcutool.target_image import inspect_image
from mcutool.target_probe import check_target, open_probe, program, select_interface
from tests.support.target import APP, ProbeTarget, Loader


IMAGE = inspect_image("PY32F030x8", "main.bin", APP)


def test_flash_requires_halt_full_readback_and_running_core():
    """AI:验证停核、按扇区写、独立回读和复位启动。@return 无。"""
    target = ProbeTarget()
    check_target(target, IMAGE.profile)
    result = program(SimpleNamespace(target=target), IMAGE, lambda *_: None, Loader)
    assert target.calls == [("load", 0x08000000, APP), "reset", "write", ("read", 0x08000000, 12), "reset", "resume"]
    assert result["verified_bytes"] == 12 and result["running"]


def test_halt_or_compare_failure_never_runs_unverified_image():
    """AI:停核失败不写入；校验失败不启动、不再次写入。@return 无。"""
    target = ProbeTarget()
    target.halted = False
    with pytest.raises(ToolError, match="暂停"):
        program(SimpleNamespace(target=target), IMAGE, lambda *_: None, Loader)
    assert "write" not in target.calls
    target.halted = True
    target.content = APP[:-1]+b"\xff"
    with pytest.raises(ToolError, match="0x0800000B"):
        program(SimpleNamespace(target=target), IMAGE, lambda *_: None, Loader)
    assert target.calls.count("write") == 1 and "resume" not in target.calls


def test_sleeping_application_is_distinct_from_failed_start():
    """AI:启动后进入休眠与停核、锁死的读回结论应不同。@return 无。"""
    target = ProbeTarget()
    target.get_state = lambda: Target.State.SLEEPING
    result = program(SimpleNamespace(target=target), IMAGE, lambda *_: None, Loader)
    assert result["core_state"] == "sleeping" and not result["running"]
    target.get_state = lambda: Target.State.LOCKUP
    with pytest.raises(ToolError, match="锁死"):
        program(SimpleNamespace(target=target), IMAGE, lambda *_: None, Loader)


def test_exactly_one_matching_usb_serial_and_core_are_required():
    """AI:前缀匹配、重复探针、内核不符均拒绝。@return 无。"""
    a = SimpleNamespace(serial_number="123456ABCDEF")
    b = SimpleNamespace(serial_number="123456ABCDE0")
    assert select_interface([a, b], a.serial_number) is a
    for devices in ([b], [a, a], [SimpleNamespace(serial_number=a.serial_number + "2")]):
        with pytest.raises(ToolError):
            select_interface(devices, a.serial_number)
    target = ProbeTarget()
    target.read32 = lambda _: 0x410fc231
    with pytest.raises(ToolError, match="内核"):
        check_target(target, IMAGE.profile)


@pytest.mark.parametrize("broken", [True, False])
def test_dap_opens_once_and_releases_usb_even_when_first_response_is_invalid(monkeypatch, broken):
    """AI:用真实 pyOCD 握手验证不会重复打开且异常时也释放 USB。@param monkeypatch 隔离外设与芯片包。@param broken 是否损坏首包。@return 无。"""
    events = []
    interface = PyUSBv2(SimpleNamespace(idVendor=0x1234, idProduct=1, product="CMSIS-DAP",
                                         manufacturer="Test", serial_number="ABCDEF123456"))

    def opened():
        """AI:只模拟底层打开，不允许实际枚举或连接。@return 无。"""
        events.append("open")
        assert interface.closed
        interface.closed = False

    def closed():
        """AI:记录接口释放，重复关闭也应使测试失败。@return 无。"""
        events.append("close")
        assert not interface.closed
        interface.closed = True

    def reply():
        """AI:模拟 DAP 信息与配置命令，不模拟芯片访问。@return 应答字节。"""
        command = events[-1]
        if broken:
            return b"\xff\x00"
        if command[0] == 0:
            data = {0xfe:b"\x04", 0xff:b"\x40\x00", 0xf0:b"\x01", 4:b"2.1.0\0", 9:b"0.1\0"}.get(command[1], b"")
            return bytes([0, len(data)]) + data
        assert command[0] in (1, 2, 3, 4, 0x11, 0x13)
        return bytes([command[0], int(command[0] == 2)])

    monkeypatch.setattr(PyUSBv2, "get_all_connected_interfaces", staticmethod(lambda: [interface]))
    monkeypatch.setattr(interface, "open", opened)
    monkeypatch.setattr(interface, "close", closed)
    monkeypatch.setattr(interface, "write", lambda data: events.append(bytes(data)))
    monkeypatch.setattr(interface, "read", reply)
    monkeypatch.setattr("mcutool.target_probe.load_profile", lambda _: "cortex_m")
    monkeypatch.setattr("mcutool.target_probe.check_target", lambda *_: None)
    monkeypatch.setattr(Board, "init", lambda board: board.session.probe.connect(DebugProbe.Protocol.SWD))
    monkeypatch.setattr(Board, "uninit", lambda _: None)
    with_probe = open_probe(IMAGE.profile, interface.serial_number, 1000000)
    if broken:
        with pytest.raises(ProbeError), with_probe:
            pytest.fail("异常探针不应进入调试")
        assert events == ["open", b"\x00\xfe", "close"]
    else:
        with with_probe as session:
            assert session.options["connect_mode"] == "attach" and not session.options["auto_unlock"]
            assert session.probe.wire_protocol == DebugProbe.Protocol.SWD
            assert events.count(b"\x02\x01") == 1 and b"\x11\x40\x42\x0f\x00" in events
        assert events[-2:] == [b"\x03", "close"]
        assert events.count("open") == events.count("close") == 1
    assert interface.closed
