"""AI:无线调试只经过当前已配对的设备，验证真 HTTP 信封和 pyOCD 的收发约定。"""
from contextlib import closing, contextmanager
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest
from pyocd.board.board import Board
from pyocd.probe.debug_probe import DebugProbe
from pyocd.probe.pydapaccess.interface.pyusb_v2_backend import PyUSBv2

from mcutool.app import create_app
from mcutool.errors import ToolError
from mcutool.target_image import profile_for
from mcutool.target_probe import open_probe
from mcutool.transports import HttpTransport
from tests.support.target import A34, APP, Loader, Target
from tests.test_target_runtime import enable, options, submit, wait_for


def test_wifi_dap_handshake_never_enumerates_usb(monkeypatch):
    """AI:真实 pyOCD 使用无线接口完成信息、时钟、SWD 和断开。@param monkeypatch 隔离芯片及硬件。@return 无。"""
    from mcutool.target_wifi import WifiDap
    commands, calls = [], []

    def exchange(params):
        """AI:只在内存中回复标准握手。@param params 批量请求。@return 同号有序响应。"""
        calls.append(params)
        frames = []
        for data in params["frames"]:
            cmd = bytes.fromhex(data)
            commands.append(cmd)
            if cmd[0] == 0:
                payload = {0xfe:b"\x04",0xff:b"\x00\x02",0xf0:b"\x01",4:b"2.1.0\0",9:b"0.1\0"}.get(cmd[1], b"")
                frames.append((bytes([0,len(payload)])+payload).hex())
            else:
                assert cmd[0] in (1,2,3,4,0x11,0x13)
                frames.append(bytes([cmd[0],int(cmd[0]==2)]).hex())
        return {**params, "frames":frames}

    monkeypatch.setattr(PyUSBv2, "get_all_connected_interfaces", staticmethod(lambda: pytest.fail("无线模式不允许枚举 USB")))
    monkeypatch.setattr("mcutool.target_probe.load_profile", lambda _: "cortex_m")
    monkeypatch.setattr("mcutool.target_probe.check_target", lambda *_: None)
    monkeypatch.setattr(Board, "init", lambda board: board.session.probe.connect(DebugProbe.Protocol.SWD))
    monkeypatch.setattr(Board, "uninit", lambda _: None)
    wifi = WifiDap("ABCDEF123456", exchange)
    with open_probe(profile_for("PY32F030x8"), wifi.serial_number, 1000000, wifi=wifi) as session:
        assert session.probe.wire_protocol == DebugProbe.Protocol.SWD
        assert wifi.packet_size == 512 and wifi.packet_count == 4
    assert commands.count(b"\x02\x01") == 1 and b"\x11\x40\x42\x0f\x00" in commands
    assert commands[-1] == b"\x03" and wifi.closed
    assert calls[0]["op"] == "open" and calls[-1]["op"] == "close"
    assert len({p["link"] for p in calls}) == 1 and [p["step"] for p in calls] == list(range(len(calls)))


@pytest.mark.parametrize("change", [{"link":"other"}, {"step":0}, {"step":True}, {"frames":[]},
                                    {"frames":["0201","0300"]}, {"frames":["1100","xx"]},
                                    {"frames":["1100","03"*65]}, {"frames":["1100","03 00"]}])
def test_invalid_wireless_reply_rejects_whole_batch_without_replay(change):
    """AI:首帧正确也不能消费错批次或破损尾帧。@param change 应答差异。@return 无。"""
    from mcutool.target_wifi import WifiDap
    calls = []

    def exchange(params):
        """AI:注入应答错误。@param params 原请求。@return 被改动回复。"""
        calls.append(params)
        if params["op"] != "transfer":
            return params
        assert params["frames"] == ["1140420f00","03"]
        return {**params, "frames":["1100","0300"], **change}

    wifi = WifiDap("ABCDEF123456", exchange)
    wifi.open()
    wifi.set_packet_count(2)
    wifi.write([0x11,0x40,0x42,0x0f,0])
    wifi.write([3])
    with pytest.raises(ToolError):
        wifi.read()
    with pytest.raises(ToolError):
        wifi.write([3])
    wifi.close()
    assert [c["op"] for c in calls].count("transfer") == 1


@pytest.mark.parametrize("drop", [False, True])
def test_wifi_flash_rtt_uses_authenticated_rpc_and_cannot_replay(monkeypatch, tmp_path, drop):
    """AI:用原 HTTP 传输和模拟板验证 Wi-Fi 任务、鉴权、断线及幂等。@param monkeypatch 替换网络末端。@param tmp_path 隔离目录。@param drop 写入时丢失回执。@return 无。"""
    board, target = A34(), Target()
    requests = []

    async def remote(self, request):
        """AI:核对设备令牌与绑定身份，模拟板只接收同源请求。@param request 设备 HTTP 请求。@return HTTP 应答。"""
        assert str(request.url) == "http://swio.test/rpc" and request.headers["authorization"] == "Bearer fixture"
        body = json.loads(await request.aread())
        requests.append(body)
        response = await board.request(body)
        if drop and body["method"] == "swd.dap" and body["params"]["op"] == "transfer":
            raise httpx.ReadTimeout("lost")
        return httpx.Response(200, json=response)

    @contextmanager
    def probe(profile, serial, hz, *, wifi):
        """AI:只对模拟板发起调试请求。@param profile 型号。@param serial 板号。@param hz 时钟。@param wifi 无线通道。@return 模拟目标。"""
        assert profile.name == "PY32F030x8" and wifi.serial_number == serial == "ABCDEF123456" and hz == 1000000
        with closing(wifi):
            wifi.open()
            yield SimpleNamespace(target=target, wifi=wifi)

    class WirelessLoader(Loader):
        """AI:将一次写入模拟为一个需要应答的 DAP 请求。"""
        def __init__(self, session, **options):
            """AI:绑定测试接口。@param session 会话。@param options 加载参数。@return 无。"""
            super().__init__(session, **options)
            self.wifi = session.wifi

        def commit(self):
            """AI:仅对内存工具查询能力字节。@return 无。"""
            super().commit()
            self.wifi.write([0, 0xf0])
            assert bytes(self.wifi.read()) == b"\x00\x01\x01"

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", remote)
    app = create_app(tmp_path, token="local", test_mode=True, probe_factory=probe, loader_factory=WirelessLoader,
                     transport_factory=lambda spec: HttpTransport(spec["address"], spec["token"]))
    with TestClient(app, headers={"Authorization":"Bearer local"}) as client:
        client.headers["X-Session-ID"] = client.post("/api/sessions",json={"kind":"web","name":"无线"}).json()["session_id"]
        assert client.post("/api/connect",json={"kind":"http","address":"http://swio.test","token":"fixture"}).is_success
        assert client.post("/api/control/claim",json={}).is_success
        enable(client, board)
        assert submit(client,"swd.dap","raw",{})["error"]["code"] == "METHOD_NOT_FOUND"
        image = client.post("/api/target/image?target=PY32F030x8&filename=demo.bin", content=APP).json()
        args = {**options(board, 1), "target":"PY32F030x8", "hz":1000000, "sha256":image["sha256"],
                "confirm_flash":True, "rtt":{"channel":1,"address":None}}
        assert submit(client,"target.flash","wireless",args)["state"] == "accepted"
        result = wait_for(client, "/api/jobs/wireless", "state", {"unknown", "failed", "succeeded"})
        assert result["transport"] == "http" and client.get("/api/jobs/setup").json()["transport"] == "http"
        if drop:
            assert result["state"] == "unknown" and "resume" not in target.calls
        else:
            assert result["state"] == "succeeded", result
            status = wait_for(client, "/api/status", "received", {4})
            assert status["transport"] == "http" and status["flash"]["verified_bytes"] == 12
            assert status["listening_at"] >= result["created_at"] and status["actor"] == "无线"
            assert client.post("/api/target/stop",json={"request_id":"wireless"}).is_success
            wait_for(client, "/api/status", "stage", {"stopped"})
            assert not board.state["swd"]["dap_active"]
            assert submit(client,"target.flash","wireless",args) == result
        assert target.calls.count("write") == 1
        ops = [p for p in requests if p["method"]=="swd.dap"]
        assert [p["params"]["op"] for p in ops] == (["open","transfer"] if drop else ["open","transfer","close"])
        assert all(p["controller"] == board.owner and p["boot_id"] == board.boot and
                   p["params"]["device_id"] == board.device_id and p["params"]["swd_revision"] == 1 for p in ops)
        assert "fixture" not in json.dumps(client.get("/api/status").json())
