"""AI:供 Playwright 使用的 A3.4 独立后台，仅本机显式测试环境可启动。"""
from contextlib import closing, contextmanager, ExitStack
import os
from pathlib import Path
import struct
from types import SimpleNamespace

from mcutool.app import create_app
from tests.support.target import A34, Loader, Target


@contextmanager
def probe(profile, serial, hz, *, wifi=None):
    """AI:返回内存探针与两个上行通道。@param profile 目标。@param serial 板号。@param hz 时钟。@param wifi 无线接口。@return 模拟连接。"""
    assert profile.name == "PY32F030x8" and serial == "ABCDEF123456" and hz == 1000000
    target = Target()
    log = "启动完成\r\n传感器已就绪\r\n".encode()
    struct.pack_into("<6I", target.data, 0x118, 0, 0x20000200, 1024, len(log), 0, 0)
    target.data[0x200:0x200+len(log)] = log
    with ExitStack() as stack:
        if wifi is not None:
            stack.enter_context(closing(wifi))
            wifi.open()
            wifi.write([0, 0xf0])
            assert wifi.read() == b"\x00\x01\x01"
        yield SimpleNamespace(target=target)


board = A34()
app = create_app(Path(os.environ["MCUTOOL_E2E_DIR"]) / "target-runtime", test_mode=True,
                 transport_factory=lambda _: board, probe_factory=probe, loader_factory=Loader)
