"""AI:从工作台 HTTP 入口验证 A3.4 协议和同一探针上的共享任务。"""
from contextlib import contextmanager
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from mcutool.app import create_app
from mcutool.errors import ToolError
from tests.support.target import A34, APP, Loader, Target


@pytest.fixture
def bench(tmp_path):
    """AI:用独立后台和模拟设备执行完整任务。@param tmp_path 隔离目录。@return 客户端、对端和探针。"""
    board, target = A34(), Target()

    @contextmanager
    def probe(profile, serial, hz):
        """AI:核对传给调试连接的实际选择。@param profile 型号。@param serial 身份。@param hz 频率。@return 调试会话。"""
        assert (profile.name, serial, hz) == ("PY32F030x8", "ABCDEF123456", 1000000)
        try:
            yield SimpleNamespace(target=target)
        finally:
            target.closed = True

    app = create_app(tmp_path, token="test", test_mode=True, transport_factory=lambda _: board,
                     probe_factory=probe, loader_factory=Loader)
    with TestClient(app, headers={"Authorization":"Bearer test"}) as client:
        identity = client.post("/api/sessions", json={"name":"操作", "kind":"web"}).json()
        client.headers["X-Session-ID"] = identity["session_id"]
        yield client, board, target


def submit(client, method, rid, params):
    """AI:提交单次命令。@param client 客户端。@param method 动作。@param rid 任务号。@param params 参数。@return 接口结果。"""
    return client.post("/api/commands", json={"request_id":rid, "method":method, "params":params}).json()


def wait_for(client, path, key, values):
    """AI:等到明确阶段，避免假定后台速度。@param client 客户端。@param path 入口。@param key 字段。@param values 允许值。@return 最后结果。"""
    deadline = time.monotonic() + 5
    while True:
        result = client.get(path).json()
        item = result["target"] if path == "/api/status" else result
        if item[key] in values:
            return item
        assert time.monotonic() < deadline, item
        time.sleep(.02)


def connect(client):
    """AI:连接并取得操作权。@param client 入口。@return 无。"""
    assert client.post("/api/connect", json={"kind":"usb", "port":"TEST"}).is_success
    assert client.post("/api/control/claim", json={}).is_success


def options(board, revision):
    """AI:绑定板、启动和调试口版本。@param board 对端。@param revision 调试口修订号。@return 参数。"""
    return {"device_id":board.device_id, "boot_id":board.boot, "swd_revision":revision}


def enable(client, board):
    """AI:显式选择自供电 3.3 V。@param client 入口。@param board 对端。@return 无。"""
    setup = {**options(board, 0), "target":"PY32F030x8", "voltage_mv":3300, "supply":False, "wiring_confirmed":True, "confirm_5v":False}
    assert submit(client, "swd.configure", "setup", setup)["state"] == "accepted"
    wait_for(client, "/api/jobs/setup", "state", {"succeeded"})


def test_preview_without_device_then_program_once_and_read_shared_rtt(bench):
    """AI:文件可离线核对，重交不重写，采集与校验结论独立。@param bench 隔离环境。@return 无。"""
    client, board, target = bench
    cat = client.get("/api/target/profiles").json()
    assert any(row["name"] == "PY32F030x8" for row in cat["profiles"])
    image = client.post("/api/target/image?target=PY32F030x8&filename=demo.bin", content=APP).json()
    assert image["size"] == 12 and not board.requests
    connect(client)
    enable(client, board)
    args = {**options(board, 1), "target":"PY32F030x8", "hz":1000000, "sha256":image["sha256"],
            "confirm_flash":True, "rtt":{"channel":1, "address":None}}
    assert submit(client, "target.flash", "demo", args)["state"] == "accepted"
    live = wait_for(client, "/api/status", "stage", {"listening"})
    assert live["address"] == 0x20000100
    assert submit(client, "target.flash", "demo", args)["result"]["verified_bytes"] == len(APP)
    assert submit(client, "target.flash", "other", args)["error"]["code"] == "BUSY"
    assert client.post("/api/disconnect").json()["error"]["code"] == "BUSY"
    wait_for(client, "/api/status", "received", {4})
    other = client.post("/api/sessions", json={"kind":"mcp","name":"旁观"}).json()
    headers = {"X-Session-ID":other["session_id"]}
    data = client.get("/api/data/rtt").json()
    assert data == client.get("/api/data/rtt", headers=headers).json()
    assert data["items"][0]["data_hex"] == "41424344"
    assert not client.post("/api/target/stop", headers=headers, json={"request_id":"demo"}).is_success
    assert client.post("/api/target/stop", json={"request_id":"demo"}).is_success
    wait_for(client, "/api/status", "stage", {"stopped"})
    assert target.calls.count("write") == 1 and target.closed
    assert client.get("/api/jobs/demo").json()["state"] == "succeeded"
    assert client.get("/api/data/rtt").json() == data
    assert not any(r["method"].startswith("target.") for r in board.requests)


def test_voltage_confirmation_state_change_and_power_interlocks(bench):
    """AI:5V 必须二次确认，禁止不适用的型号和供电并联，未关闭不允许换档。@param bench 隔离环境。@return 无。"""
    client, board, _ = bench
    connect(client)
    setup = {**options(board, 0), "target":"PY32F030x8", "voltage_mv":5000, "supply":True,
             "wiring_confirmed":True, "confirm_5v":False}
    assert submit(client, "swd.configure", "no5", setup)["error"]["code"] == "INVALID_PARAMS"
    setup["confirm_5v"] = True
    assert submit(client, "swd.configure", "bad5", {**setup, "target":"STM32F103C8"})["error"]["code"] == "INVALID_VOLTAGE"
    board.state["power"] = "external"
    assert submit(client, "swd.configure", "pwr", setup)["error"]["code"] == "POWER_CONFLICT"
    board.state["power"] = "off"
    assert submit(client, "swd.configure", "stale", {**setup, "boot_id":"previous"})["error"]["code"] == "STALE_STATE"
    assert not any(r["method"] == "swd.configure" for r in board.requests)
    enable(client, board)
    assert submit(client, "swd.configure", "swap", {**setup, "swd_revision":1})["error"]["code"] == "BUSY"
    assert submit(client, "power.select", "switch", {"source":"battery"})["error"]["code"] == "BUSY"
    assert client.post("/api/control/release").json()["error"]["code"] == "BUSY"
    off = {**options(board, 1), "target":"", "voltage_mv":0, "supply":False, "wiring_confirmed":False, "confirm_5v":False}
    assert submit(client, "swd.configure", "off", off)["state"] == "accepted"
    wait_for(client, "/api/jobs/off", "state", {"succeeded"})
    assert client.post("/api/control/release").is_success


def test_missing_pack_is_reported_before_connecting(bench, tmp_path, monkeypatch):
    """AI:安装包不完整时明确提示，不打开串口或探针。@param bench 测试环境。@param tmp_path 空目录。@param monkeypatch 环境隔离。@return 无。"""
    client, board, target = bench
    monkeypatch.setenv("MCUTOOL_PACK_ROOT", str(tmp_path))
    result = client.get("/api/target/check?target=PY32F030x8").json()
    assert result["error"]["code"] == "PACK_MISSING"
    assert not board.requests and not target.calls


def test_new_board_cannot_enter_legacy_usb_bootloader(bench):
    """AI:复合 USB 板不可启动面向旧 USB 串口的工具板升级。@param bench 隔离环境。@return 无。"""
    client, board, _ = bench
    connect(client)
    assert client.post("/api/firmware/prepare").json()["error"]["code"] == "FIRMWARE_UNSUPPORTED"
    request = {"device_id":board.device_id, "boot_id":board.boot, "version":"0.1.4"}
    assert client.post("/api/firmware/install", json=request).json()["error"]["code"] == "FIRMWARE_UNSUPPORTED"
    assert client.get("/api/status").json()["connected"]


def prepared(bench):
    """AI:按本机文件预览的结果构造请求。@param bench 隔离环境。@return 已绑定的请求参数。"""
    client, board, _ = bench
    connect(client)
    enable(client, board)
    image = client.post("/api/target/image?target=PY32F030x8&filename=demo.bin", content=APP).json()
    return {**options(board, 1), "target":"PY32F030x8", "hz":1000000, "sha256":image["sha256"],
            "confirm_flash":True, "rtt":None}


def test_preflight_refuses_missing_rights_changed_image_and_unsupported_clock(bench):
    """AI:不允许旁观者、错误指纹或未声明档位接触目标。@param bench 隔离环境。@return 无。"""
    client, _, target = bench
    args = prepared(bench)
    sid = client.post("/api/sessions", json={"name":"观察", "kind":"web"}).json()["session_id"]
    response = client.post("/api/commands", headers={"X-Session-ID":sid},
                           json={"request_id":"other", "method":"target.flash", "params":args})
    assert response.json()["error"]["code"] == "NOT_OWNER"
    for change, code in [
        ({"confirm_flash":False}, "INVALID_PARAMS"), ({"confirm_flash":1}, "INVALID_PARAMS"),
        ({"sha256":"0"*64}, "STALE_IMAGE"), ({"target":"PY32F030x7"}, "STALE_STATE"),
        ({"hz":20000000}, "INVALID_CLOCK"), ({"rtt":{"channel":0, "address":0x40000000}}, "INVALID_RTT"),
    ]:
        assert submit(client, "target.flash", "no-write", {**args, **change})["error"]["code"] == code
    assert not target.calls


def test_flash_result_survives_rtt_initialisation_failure(bench):
    """AI:未初始化日志的应用仍保留已校验和已运行的结论。@param bench 隔离环境。@return 无。"""
    client, _, target = bench
    args = prepared(bench)
    args["rtt"] = {"channel":7,"address":None}
    submit(client, "target.flash", "no-rtt", args)
    status = wait_for(client, "/api/status", "stage", {"failed"})
    assert status["failed_at"] == "locating" and status["flash"]["verified_bytes"] == 12
    assert client.get("/api/jobs/no-rtt").json()["state"] == "succeeded"
    assert target.closed


def test_usb_failure_is_unknown_and_never_replays_after_same_request(bench, monkeypatch):
    """AI:模拟写入途中 USB 异常，结果未知且按编号查询不会重写。@param bench 隔离环境。@param monkeypatch 测试加载器。@return 无。"""
    client, _, target = bench
    args = prepared(bench)

    def fail(self):
        """AI:写入动作开始后模拟传输中断。@return 无。"""
        self.calls.append("write")
        raise OSError("USB interrupted")

    monkeypatch.setattr(Loader, "commit", fail)
    submit(client, "target.flash", "usb-lost", args)
    result = wait_for(client, "/api/jobs/usb-lost", "state", {"unknown","failed"})
    assert result["state"] == "unknown"
    assert submit(client, "target.flash", "usb-lost", args) == result
    assert target.calls.count("write") == 1 and "resume" not in target.calls and target.closed


def test_swd_capture_ends_on_control_link_loss_and_keeps_received_bytes(bench):
    """AI:控制口断开后结束接收，读取保留日志不再访问硬件。@param bench 隔离环境。@return 无。"""
    client, board, target = bench
    connect(client)
    enable(client, board)
    args = {**options(board, 1), "target":"PY32F030x8", "hz":1000000, "rtt":{"channel":1,"address":None}}
    submit(client, "target.rtt", "stream", args)
    wait_for(client, "/api/status", "received", {4})
    board.fail_next = "CONNECTION_ERROR"
    status = wait_for(client, "/api/status", "stage", {"failed"})
    assert status["error"]["code"] == "TARGET_LINK_LOST"
    assert target.closed and client.get("/api/data/rtt").json()["items"][0]["data_hex"] == "41424344"


def test_busy_uart_does_not_displace_pending_flash_or_terminal_result(bench, monkeypatch):
    """AI:烧录中积累超过一页串口命令后，页面仍能收到受理号对应的最终结果。@param bench 隔离环境。@param monkeypatch 控制模拟写入时间。@return 无。"""
    from threading import Event
    client, _, _ = bench
    args = prepared(bench)
    args["rtt"] = {"channel":1, "address":None}
    writing, finish = Event(), Event()

    def hold(self):
        """AI:模拟写入等待，确保串口操作发生在烧录中。@return 无。"""
        writing.set()
        assert finish.wait(12)

    monkeypatch.setattr(Loader, "commit", hold)
    assert submit(client, "target.flash", "long-flash", args)["state"] == "accepted"
    try:
        assert writing.wait(5)
        for i in range(31):
            rid = f"tx-{i}"
            assert submit(client, "uart.tx", rid, {"enabled":False})["state"] == "accepted"
            wait_for(client, f"/api/jobs/{rid}", "state", {"succeeded"})
        jobs = client.get("/api/status").json()["jobs"]
        assert [j["state"] for j in jobs if j["request_id"] == "long-flash"] == ["running"]
    finally:
        finish.set()
    wait_for(client, "/api/status", "stage", {"listening"})
    jobs = client.get("/api/status").json()["jobs"]
    assert len(jobs) == 31 and jobs[0]["request_id"] == "tx-30"
    assert [j["state"] for j in jobs if j["request_id"] == "long-flash"] == ["succeeded"]
    assert client.post("/api/target/stop", json={"request_id":"long-flash"}).is_success
    wait_for(client, "/api/status", "stage", {"stopped"})


def test_expired_owner_does_not_trap_rtt_or_consume_other_clients(bench):
    """AI:退出页面不停止采集，核对版本后新操作者可以接管并停止。@param bench 隔离环境。@return 无。"""
    client, board, target = bench
    connect(client)
    enable(client, board)
    args = {**options(board, 1), "target":"PY32F030x8", "hz":1000000, "rtt":{"channel":1,"address":None}}
    submit(client, "target.rtt", "stream", args)
    wait_for(client, "/api/status", "received", {4})
    client.delete("/api/sessions/current")
    client.headers["X-Session-ID"] = client.post("/api/sessions", json={"name":"接手","kind":"web"}).json()["session_id"]
    snapshot = client.get("/api/status").json()
    assert snapshot["target"]["active"] and not snapshot["control"]["owner_active"]
    assert client.post("/api/control/claim", json={"takeover":True,"expected_revision":snapshot["control"]["revision"],
        "expected_device_revision":snapshot["device_state"]["revision"]}).is_success
    assert client.post("/api/target/stop", json={"request_id":"stream"}).is_success
    wait_for(client, "/api/status", "stage", {"stopped"})
    assert target.closed and not target.calls


@pytest.mark.parametrize("field,value", [("voltage_mv", 5000), ("supply", True), ("target", "PY32F030x7")])
def test_rtt_stops_if_port_changes_without_revision(bench, field, value):
    """AI:模拟板端状态突变但遗漏更新修订号。@param bench 测试工具。@param field 变化字段。@param value 新值。@return 无。"""
    client, board, target = bench
    connect(client)
    enable(client, board)
    args = {**options(board, 1), "target":"PY32F030x8", "hz":1000000, "rtt":{"channel":1,"address":None}}
    submit(client, "target.rtt", "port-change", args)
    wait_for(client, "/api/status", "received", {4})
    board.state["swd"][field] = value
    status = wait_for(client, "/api/status", "stage", {"failed"})
    assert status["error"]["code"] == "TARGET_LINK_LOST" and target.closed
    assert client.get("/api/status").json()["connected"]
    assert client.get("/api/data/rtt").json()["items"][0]["data_hex"] == "41424344"
    assert len(target.writes) == 1


def test_unconfirmed_output_never_reuses_previous_off_state(bench, monkeypatch):
    """AI:板上已打开 VCC 但回执不完整时，不得按旧关闭状态立即接通主电源。@param bench 隔离环境。@param monkeypatch 模拟损坏回执。@return 无。"""
    client, board, _ = bench
    connect(client)
    execute = board.execute

    def incomplete(method, params, controller):
        """AI:设备实际执行一次，只丢弃状态字段。@param method 命令。@param params 参数。@param controller 身份。@return 对端结果。"""
        result = execute(method, params, controller)
        if method == "swd.configure":
            return {"revision":1}
        return result

    monkeypatch.setattr(board, "execute", incomplete)
    args = {**options(board,0), "target":"PY32F030x8","voltage_mv":3300,"supply":True,
            "wiring_confirmed":True,"confirm_5v":False}
    submit(client, "swd.configure", "uncertain", args)
    wait_for(client, "/api/jobs/uncertain", "state", {"unknown"})
    assert board.state["swd"]["supply"]
    assert submit(client, "power.select", "battery", {"source":"battery"})["error"]["code"] == "BUSY"
    assert not any(r["method"] == "power.select" for r in board.requests)


def test_other_device_serial_is_rejected(bench, monkeypatch):
    """AI:设备证据必须来自同一块 USB 板。@param bench 隔离环境。@param monkeypatch 修改身份。@return 无。"""
    client, board, _ = bench
    args = {**options(board,0), "target":"PY32F030x8","voltage_mv":3300,"supply":False,
            "wiring_confirmed":True,"confirm_5v":False}
    monkeypatch.setattr(board,"device_id","MCUTOOL-000000000000")
    connect(client)
    args.update(options(board,0))
    assert submit(client,"swd.configure","bad-serial",args)["error"]["code"] == "INVALID_SWD"
    assert not any(r["method"] == "swd.configure" for r in board.requests)


def test_desktop_update_waits_for_explicit_rtt_stop_and_disarm(bench):
    """AI:即使启动日志的任务已经成功，安装桌面更新也不能停止采集或调试供电。@param bench 隔离环境。@return 无。"""
    client, board, _ = bench
    stopped = []
    client.app.state.shutdown_callback = lambda: stopped.append(True)
    connect(client)
    enable(client, board)
    desktop = client.post("/api/sessions",json={"kind":"desktop","name":"桌面"}).json()
    headers = {"X-Session-ID":desktop["session_id"]}
    args = {**options(board, 1), "target":"PY32F030x8", "hz":1000000, "rtt":{"channel":1,"address":None}}
    submit(client, "target.rtt", "live", args)
    wait_for(client, "/api/status", "received", {4})
    endpoint = "/api/runtime/shutdown?update=true"
    assert client.post(endpoint, headers=headers).json()["error"]["code"] == "BUSY"
    assert client.get("/api/status").json()["target"]["active"]
    assert client.post("/api/target/stop",json={"request_id":"live"}).is_success
    wait_for(client, "/api/status", "stage", {"stopped"})
    assert client.post(endpoint, headers=headers).json()["error"]["code"] == "BUSY"
    assert not stopped and board.state["swd"]["voltage_mv"] == 3300
    off = {**options(board,1), "target":"", "voltage_mv":0, "supply":False, "wiring_confirmed":False,"confirm_5v":False}
    assert submit(client, "swd.configure", "off", off)["state"] == "accepted"
    wait_for(client, "/api/jobs/off", "state", {"succeeded"})
    assert client.post(endpoint, headers=headers).json()["shutdown_requested"] and stopped == [True]


@pytest.mark.parametrize("spec", [{"kind":"http","address":"http://test","token":"fixture"}, {"kind":"usb","port":"TEST"}])
def test_observer_can_disconnect_but_owner_must_disarm(bench, spec):
    """AI:两种连接的旁观者均可离开，持权时必须先关闭调试口。@param bench 模拟工具。@param spec 连接方式。@return 无。"""
    client, board, _ = bench
    board.state["swd"].update(voltage_mv=3300, supply=True, target="PY32F030x8", ready=True, can_enable=False, revision=1)
    assert client.post("/api/connect", json=spec).is_success
    assert client.post("/api/disconnect").is_success
    assert client.post("/api/connect", json=spec).is_success
    assert client.post("/api/control/claim", json={}).is_success
    assert submit(client, "power.select", "power", {"source":"battery"})["error"]["code"] == "BUSY"
    assert client.post("/api/disconnect").json()["error"]["code"] == "BUSY"
    assert client.post("/api/control/release").json()["error"]["code"] == "BUSY"
    assert board.state["swd"]["supply"] and board.state["swd"]["revision"] == 1
    assert not any(r["method"] in ("swd.configure", "power.select") for r in board.requests)


def test_wifi_switch_is_independent_of_data_and_prevents_network_reconfiguration(bench, monkeypatch):
    """AI:只有开关能力时允许 Wi-Fi 控制，禁止改网、烧录、RTT 及转用 USB。@param bench 隔离后台。@param monkeypatch 设备能力。@return 无。"""
    client, board, target = bench
    execute = board.execute

    def control_only(method, params, controller):
        """AI:模拟仅开放电气控制的设备。@param method 方法。@param params 参数。@param controller 操作者。@return 设备回复。"""
        result = execute(method, params, controller)
        if method == "device.info":
            result["capabilities"] = ["swd.configure", "telemetry.read"]
            result["swd"].pop("clocks_hz")
        return result

    monkeypatch.setattr(board, "execute", control_only)
    assert client.post("/api/connect",json={"kind":"http","address":"http://test","token":"fixture"}).is_success
    assert client.post("/api/control/claim",json={}).is_success
    enable(client, board)
    assert board.state["swd"]["voltage_mv"] == 3300
    assert submit(client, "network.connect", "drop", {})["error"]["code"] == "BUSY"
    assert submit(client, "network.configure", "ssid", {"ssid":"test","password":""})["error"]["code"] == "BUSY"
    args = {**options(board, 1), "target":"PY32F030x8", "hz":1000000, "rtt":{"channel":1,"address":None}}
    assert submit(client, "target.rtt", "listen", args)["error"]["code"] == "METHOD_NOT_FOUND"
    assert submit(client, "target.flash", "flash", {**args, "sha256":"0"*64, "confirm_flash":True})["error"]["code"] == "METHOD_NOT_FOUND"
    assert not target.calls
    off = {**options(board, 1), "target":"", "voltage_mv":0, "supply":False, "wiring_confirmed":False,"confirm_5v":False}
    assert submit(client, "swd.configure", "off", off)["state"] == "accepted"
    wait_for(client, "/api/jobs/off", "state", {"succeeded"})
    assert submit(client, "network.connect", "reconnect", {})["state"] == "accepted"
    wait_for(client, "/api/jobs/reconnect", "state", {"succeeded"})
    assert client.post("/api/disconnect").is_success
    assert [r["params"]["voltage_mv"] for r in board.requests if r["method"]=="swd.configure"] == [3300,0]
