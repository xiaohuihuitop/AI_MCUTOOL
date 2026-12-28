"""AI:任务去重、互锁、交接和记录的公共HTTP场景。"""
import asyncio
import json
import time
from fastapi.testclient import TestClient
import pytest
from mcutool.app import create_app
from mcutool.errors import ToolError
from mcutool.validation import validate
from tests.support.device import TestDevice


@pytest.fixture
def connected(tmp_path):
    """AI:准备显式测试设备及两个客户端。@param tmp_path 数据目录。@return 公共客户端和测试对端。"""
    device = TestDevice()
    app = create_app(tmp_path, token="test-token", transport_factory=lambda _: device, test_mode=True)
    with TestClient(app) as http:
        base = {"Authorization": "Bearer test-token"}
        one = http.post("/api/sessions", headers=base, json={"name": "操作者", "kind": "web"}).json()
        two = http.post("/api/sessions", headers=base, json={"name": "观察者", "kind": "mcp"}).json()
        a, b = {**base, "X-Session-ID": one["session_id"]}, {**base, "X-Session-ID": two["session_id"]}
        assert http.post("/api/connect", headers=a, json={"kind": "http", "address": "http://test", "token": "fixture"}).status_code == 200
        assert http.post("/api/control/claim", headers=a, json={}).status_code == 200
        yield http, a, b, device, tmp_path


def wait_job(http, headers, request_id):
    """AI:查询任务终态而不重放命令。@param http 客户端；headers 会话；request_id 编号。@return 任务。"""
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        response = http.get("/api/jobs/" + request_id, headers=headers)
        assert response.status_code == 200
        result = response.json()
        if result["state"] not in ("accepted", "running"):
            return result
        time.sleep(.02)
    raise AssertionError("任务未按预期完成")


def submit(http, headers, request_id, method, params):
    """AI:提交一次公共写请求。@param http 客户端；headers 会话；request_id 编号；method 方法；params 参数。@return HTTP响应。"""
    return http.post("/api/commands", headers=headers, json={"request_id": request_id, "method": method, "params": params})


def test_update_shutdown_leaves_recording_and_active_action_running(tmp_path):
    """AI:安装前的退出检查保护录制及在途动作。@param tmp_path 测试目录。@return 无。"""
    device = TestDevice()
    app = create_app(tmp_path, token="update-test", transport_factory=lambda _: device, test_mode=True)
    acknowledged = []
    app.state.shutdown_callback = lambda: acknowledged.append(True)
    with TestClient(app) as http:
        auth = {"Authorization": "Bearer update-test"}
        session = http.post("/api/sessions", headers=auth, json={"name":"升级测试","kind":"desktop"}).json()
        headers = {**auth, "X-Session-ID": session["session_id"]}
        assert http.post("/api/connect", headers=headers, json={"kind":"http","address":"http://test","token":"fixture"}).is_success
        assert http.post("/api/control/claim", headers=headers, json={}).is_success
        assert http.post("/api/recording/start", headers=headers, json={}).is_success
        assert http.post("/api/runtime/shutdown", headers=headers).json()["error"]["code"] == "BUSY"
        assert http.get("/api/status", headers=headers).json()["recording"]["state"] == "recording"
        assert http.post("/api/recording/stop", headers=headers, json={}).is_success
        assert submit(http, headers, "held", "keys.run", {"steps":[{"mask":1,"duration_ms":500}], "repeat":1}).is_success
        assert http.post("/api/runtime/shutdown", headers=headers).json()["error"]["code"] == "BUSY"
        assert not acknowledged and wait_job(http, headers, "held")["state"] == "succeeded"
        assert http.post("/api/runtime/shutdown", headers=headers).json()["shutdown_requested"]
        assert acknowledged == [True]


def test_request_id_deduplicates_and_conflicting_content_is_rejected(connected):
    """AI:重复请求不能产生第二次实体动作。@param connected 已连接夹具。@return 无。"""
    http, a, _, device, _ = connected
    params = {"steps": [{"mask": 3, "duration_ms": 100}, {"mask": 0, "duration_ms": 10}], "repeat": 1}
    assert submit(http, a, "once", "keys.run", params).status_code == 200
    assert submit(http, a, "once", "keys.run", params).status_code == 200
    assert wait_job(http, a, "once")["state"] == "succeeded"
    assert sum(r["method"] == "keys.run" for r in device.requests) == 1
    changed = {**params, "repeat": 2}
    assert submit(http, a, "once", "keys.run", changed).json()["error"]["code"] == "REQUEST_CONFLICT"


def test_confirm_install_finishes_only_the_observed_work(connected):
    """AI:从桌面更新入口确认当前工作，检查原记录和板端结果。@param connected 共享后台及模拟设备。@return 无。"""
    http, owner, observer, device, root = connected
    stopped = []
    http.app.state.shutdown_callback = lambda: stopped.append(True)
    session = http.post("/api/sessions", headers=owner, json={"kind":"desktop","name":"工作台"}).json()
    desktop = {**owner, "X-Session-ID":session["session_id"]}
    endpoint = "/api/runtime/shutdown?update=true"
    assert http.post(endpoint, headers=observer).json()["error"]["code"] == "NOT_OWNER"
    assert http.post("/api/recording/start", headers=owner, json={}).is_success
    first = http.post(endpoint, headers=desktop).json()
    assert "波形" in first["message"] and not stopped
    assert submit(http, owner, "hold", "keys.run", {"steps":[{"mask":1,"duration_ms":5000}],"repeat":1}).is_success
    second = http.post(endpoint+"&confirmation="+first["confirmation"], headers=desktop).json()
    assert second["confirmation"] != first["confirmation"] and not stopped
    assert http.get("/api/status", headers=observer).json()["recording"]["state"] == "recording"
    result = http.post(endpoint+"&confirmation="+second["confirmation"], headers=desktop).json()
    assert result["shutdown_requested"] and stopped == [True]
    assert device.state["keys_mask"] == 0 and http.app.state.runtime.jobs.get("hold")["state"] == "cancelled"
    metadata = next((root/"recordings").glob("*/会话.json"))
    assert json.loads(metadata.read_bytes())["state"] == "completed"


def test_update_waits_for_board_readback(connected):
    """AI:固件写入期间确认，只返回等待，读回版本后才受理退出。@param connected 测试后台。@return 无。"""
    http, owner, _, _, _ = connected
    stopped = []
    http.app.state.shutdown_callback = lambda: stopped.append(True)
    session = http.post("/api/sessions", headers=owner, json={"kind":"desktop","name":"工作台"}).json()
    desktop = {**owner, "X-Session-ID":session["session_id"]}
    endpoint = "/api/runtime/shutdown?update=true"
    firmware = http.app.state.runtime.firmware
    firmware.status = {"phase":"installing","version":"0.1.4","target":{"device_id":"fixture"}}
    confirmation = http.post(endpoint, headers=desktop).json()["confirmation"]
    assert http.post(endpoint+"&confirmation="+confirmation, headers=desktop).json()["waiting_firmware"]
    firmware.status["phase"] = "reconnecting"
    assert http.post(endpoint+"&confirmation="+confirmation, headers=desktop).json()["waiting_firmware"]
    assert not stopped
    firmware.status["phase"] = "failed"
    assert http.post(endpoint+"&confirmation="+confirmation, headers=desktop).json()["error"]["code"] == "FIRMWARE_READBACK_FAILED"
    assert not stopped
    firmware.status["phase"] = "succeeded"
    assert http.post(endpoint+"&confirmation="+confirmation, headers=desktop).json()["shutdown_requested"] and stopped


def test_charging_interlock_keeps_previous_control_state(connected):
    """AI:被拒绝操作不能先关闭充电或改变供电。@param connected 夹具。@return 无。"""
    http, a, _, _, _ = connected
    submit(http, a, "bat", "power.select", {"source": "battery"})
    assert wait_job(http, a, "bat")["state"] == "succeeded"
    submit(http, a, "chg", "charge.set", {"enabled": True})
    assert wait_job(http, a, "chg")["state"] == "succeeded"
    for source in ("off", "external"):
        submit(http, a, source, "power.select", {"source": source})
        failed = wait_job(http, a, source)
        assert failed["state"] == "failed" and failed["error"]["code"] == "INTERLOCK"
    state = http.post("/api/read", headers=a, json={"method": "device.status", "params": {}}).json()
    assert state["power"] == "battery" and state["charge"] is True


def test_cancel_finishes_cancellation_but_marks_original_keys_cancelled(connected):
    """AI:取消请求成功与原动作被取消是两个结果。@param connected 夹具。@return 无。"""
    http, a, b, _, _ = connected
    submit(http, a, "hold", "keys.run", {"steps": [{"mask": 31, "duration_ms": 3000}], "repeat": 1})
    deadline = time.monotonic() + 2
    action_id = None
    while not action_id and time.monotonic() < deadline:
        action_id = http.get("/api/jobs/hold", headers=a).json()["action_id"]
        time.sleep(.01)
    assert action_id
    state = http.get("/api/status", headers=b).json()
    takeover = http.post("/api/control/claim", headers=b, json={"takeover": True, "expected_revision": state["control"]["revision"], "expected_device_revision": state["device_state"]["revision"]})
    assert takeover.json()["error"]["code"] == "BUSY"
    submit(http, a, "cancel", "action.cancel", {"action_id": action_id})
    assert wait_job(http, a, "cancel")["state"] == "succeeded"
    assert wait_job(http, a, "hold")["state"] == "cancelled"
    assert http.post("/api/read", headers=a, json={"method": "device.status", "params": {}}).json()["keys_mask"] == 0


def test_release_before_board_reply_targets_only_the_pressed_key(connected, monkeypatch):
    """AI:板上编号晚于松开事件返回时，仍只取消原按键一次。@param connected 测试对端。@param monkeypatch 延迟回执。@return 无。"""
    http, owner, observer, device, _ = connected
    send = device.request

    async def delayed(request):
        """AI:在按键接通后延迟返回编号。@param request 设备请求。@return 原始应答。"""
        response = await send(request)
        if request["method"] == "keys.run":
            await asyncio.sleep(.2)
        return response

    monkeypatch.setattr(device, "request", delayed)
    hold = {"steps": [{"mask": 8, "duration_ms": 60000}], "repeat": 10}
    target = {"request_id": "press"}
    assert submit(http, owner, "press", "keys.run", hold).is_success
    assert submit(http, observer, "denied", "keys.stop", target).json()["error"]["code"] == "NOT_OWNER"
    assert submit(http, owner, "up", "keys.stop", target).is_success
    assert http.get("/api/jobs/press", headers=owner).json()["action_id"] is None
    assert submit(http, owner, "overlap", "keys.loop", {"steps": hold["steps"]}).json()["error"]["code"] == "BUSY"
    assert wait_job(http, owner, "up")["state"] == "succeeded"
    assert wait_job(http, owner, "press")["state"] == "cancelled"
    assert device.state["keys_mask"] == 0
    assert submit(http, owner, "next", "keys.run", hold).is_success
    assert submit(http, owner, "late", "keys.stop", target).json()["error"]["code"] == "NOT_FOUND"
    assert submit(http, owner, "up", "keys.stop", target).is_success
    assert [r["params"] for r in device.requests if r["method"] == "action.cancel"] == [{"action_id": 1}]
    assert submit(http, owner, "next-up", "keys.stop", {"request_id": "next"}).is_success
    assert wait_job(http, owner, "next")["state"] == "cancelled"


def test_infinite_key_loop_repeats_valid_chunks_until_cancelled(connected, monkeypatch):
    """AI:持续按键由后台按固件上限分块接续，取消当前板上动作同时结束循环。@param connected 夹具。@return 无。"""
    monkeypatch.setattr("mcutool.runtime.KEY_LOOP_CHUNK_MS", 300)
    http, a, _, device, _ = connected
    params = {"steps": [{"mask": 3, "duration_ms": 100}, {"mask": 7, "duration_ms": 100}, {"mask": 3, "duration_ms": 100}]}
    assert submit(http, a, "loop", "keys.loop", params).is_success
    action_id = None
    deadline = time.monotonic() + 2
    while not action_id and time.monotonic() < deadline:
        action_id = http.get("/api/jobs/loop", headers=a).json()["action_id"]
        time.sleep(.02)
    assert action_id
    deadline = time.monotonic() + 2
    while sum(request["method"] == "keys.run" for request in device.requests) < 2 and time.monotonic() < deadline:
        time.sleep(.02)
    assert sum(request["method"] == "keys.run" for request in device.requests) >= 2
    action_id = http.get("/api/jobs/loop", headers=a).json()["action_id"]
    assert submit(http, a, "loop-cancel", "action.cancel", {"action_id": action_id}).is_success
    assert wait_job(http, a, "loop-cancel")["state"] == "succeeded"
    result = wait_job(http, a, "loop")
    assert result["state"] == "cancelled"
    assert http.post("/api/read", headers=a, json={"method": "device.status", "params": {}}).json()["keys_mask"] == 0


def test_running_script_can_still_be_stopped_after_many_other_operations(connected):
    """AI:持续脚本不会被后续串口操作挤出工作台的在途动作列表。@param connected 共享测试设备。@return 无。"""
    http, owner, _, _, _ = connected
    assert submit(http, owner, "script", "keys.loop", {"steps": [{"mask": 3, "duration_ms": 1000}]}).is_success
    for i in range(31):
        request_id = f"uart-{i}"
        assert submit(http, owner, request_id, "uart.configure", {"baudrate": 115200}).is_success
        assert wait_job(http, owner, request_id)["state"] == "succeeded"
    jobs = http.get("/api/status", headers=owner).json()["jobs"]
    assert any(job["request_id"] == "script" and job["state"] == "running" for job in jobs)
    assert submit(http, owner, "stop", "keys.stop", {"request_id":"script"}).is_success
    assert wait_job(http, owner, "script")["state"] == "cancelled"


def test_stop_key_loop_during_chunk_handoff(connected, monkeypatch):
    """AI:换轮期间停止脚本，只取消正在接通的新一轮。@param connected 测试对端。@param monkeypatch 缩短分段并延迟第二轮回执。@return 无。"""
    monkeypatch.setattr("mcutool.runtime.KEY_LOOP_CHUNK_MS", 100)
    http, owner, _, device, _ = connected
    send = device.request

    async def delay_second_chunk(request):
        """AI:推迟第二轮的工具板回执。@param request 工具板请求。@return 工具板响应。"""
        result = await send(request)
        if request["id"] == "script-loop-2":
            await asyncio.sleep(.05)
        return result

    monkeypatch.setattr(device, "request", delay_second_chunk)
    assert submit(http, owner, "script", "keys.loop", {"steps":[{"mask":3,"duration_ms":100}]}).is_success
    deadline = time.monotonic() + 2
    while len(device.actions) < 2 and time.monotonic() < deadline:
        time.sleep(.005)
    assert submit(http, owner, "stop", "keys.stop", {"request_id":"script"}).is_success
    assert wait_job(http, owner, "stop")["action_id"] == 2
    assert wait_job(http, owner, "script")["state"] == "cancelled"
    assert device.state["keys_mask"] == 0 and len(device.actions) == 2


def test_unknown_result_is_not_replayed_on_manual_reconnection(connected):
    """AI:已执行但回复丢失的命令保持未知，重连不重新点击。@param connected 夹具。@return 无。"""
    http, a, _, device, _ = connected
    device.drop_response_for = "keys.run"
    params = {"steps": [{"mask": 1, "duration_ms": 100}], "repeat": 1}
    submit(http, a, "lost", "keys.run", params)
    assert wait_job(http, a, "lost")["state"] == "unknown"
    deadline = time.monotonic() + 2
    while http.get("/api/status", headers=a).json()["connected"] and time.monotonic() < deadline:
        time.sleep(.02)
    assert not http.get("/api/status", headers=a).json()["connected"]
    assert http.post("/api/connect", headers=a, json={"kind": "http", "address": "http://test", "token": "fixture"}).status_code == 200
    assert http.post("/api/control/claim", headers=a, json={}).status_code == 200
    assert submit(http, a, "lost", "keys.run", params).json()["state"] == "unknown"
    assert sum(r["method"] == "keys.run" for r in device.requests) == 1


def test_charge_cycle_reconciles_after_connection_loss_without_replay(connected):
    """AI:动作已受理且随后失联，同一次启动可查回终态。@param connected 隔离的共享后台和模拟设备。@return 无。"""
    http, a, _, device, _ = connected
    submit(http, a, "bat-cycle", "power.select", {"source": "battery"})
    assert wait_job(http, a, "bat-cycle")["state"] == "succeeded"
    params = {"on_ms": 200, "off_ms": 500, "count": 1}
    device.drop_response_for = "action.get"
    submit(http, a, "lost-cycle", "charge.run", params)
    row = wait_job(http, a, "lost-cycle")
    assert row["state"] == "unknown" and row["action_id"]
    device.drop_response_for = None
    assert http.post("/api/connect", headers=a, json={"kind": "http", "address": "http://test", "token": "fixture"}).status_code == 200
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        row = http.post("/api/jobs/lost-cycle/reconcile", headers=a).json()
        if row["state"] == "succeeded":
            break
        time.sleep(.02)
    assert row["state"] == "succeeded" and row["result"]["completed"] == 1 and not row["result"]["on"]
    assert sum(request["method"] == "charge.run" for request in device.requests) == 1


@pytest.mark.parametrize("method,params", [
    ("charge.run", {"on_ms":200, "off_ms":500, "count":1}),
    ("outputs.run", {"steps":[{"state":"battery","duration_ms":200}], "repeat":2, "finish":"off", "cancel":"external"}),
])
def test_older_firmware_receives_no_timed_output_command(tmp_path, method, params):
    """AI:旧固件缺少所请求的能力时，后台直接拒绝。@param tmp_path 隔离目录。@param method 方法。@param params 原参数。@return 无。"""
    device = TestDevice()
    app = create_app(tmp_path, token="old-fw", transport_factory=lambda _: device, test_mode=True)
    with TestClient(app) as http:
        base = {"Authorization": "Bearer old-fw"}
        session = http.post("/api/sessions", headers=base, json={"name":"旧固件测试", "kind":"mcp"}).json()
        headers = {**base, "X-Session-ID": session["session_id"]}
        original = device.execute

        def old_info(method, params, controller):
            """AI:提供旧版真实能力集合中的充电命令。@param method 方法。@param params 参数。@param controller 操作者。@return 设备响应。"""
            result = original(method, params, controller)
            if method == "device.info":
                result["capabilities"] = ["charge.set", "power.select"]
            return result

        device.execute = old_info
        assert http.post("/api/connect", headers=headers, json={"kind":"http", "address":"http://test", "token":"fixture"}).status_code == 200
        assert http.post("/api/control/claim", headers=headers, json={}).status_code == 200
        rejected = submit(http, headers, "old-cycle", method, params)
        assert rejected.json()["error"]["code"] == "METHOD_NOT_FOUND"
        assert not any(request["method"] in ("charge.run", "charge.set", "outputs.run", "power.select") for request in device.requests)


def test_timed_outputs_require_explicit_valid_terminal_states_and_durations():
    """AI:校验三路组合命令并拒绝不完整的收尾状态、过长序列及伪整数。@return 无。"""
    plan = {"steps":[{"state":"external", "duration_ms":300}], "repeat":2, "finish":"battery", "cancel":"off"}
    validate("outputs.run", plan)
    for change in ({"cancel":None}, {"finish":"external_charge"}, {"repeat":True},
                   {"steps":[{"state":"off","duration_ms":True}]},
                   {"steps":[{"state":"battery","duration_ms":60000}], "repeat":11}):
        with pytest.raises(ToolError):
            validate("outputs.run", {**plan, **change})


def test_observer_detach_and_page_absence_do_not_stop_recording(connected):
    """AI:原始记录由后台持续保存，观察者退出不停止记录。@param connected 夹具。@return 无。"""
    http, a, b, _, root = connected
    assert http.post("/api/recording/start", headers=a).status_code == 200
    assert http.delete("/api/sessions/current", headers=b).status_code == 200
    submit(http, a, "tx-on", "uart.tx", {"enabled": True})
    wait_job(http, a, "tx-on")
    submit(http, a, "binary", "uart.write", {"data_hex": "0001ff4142"})
    wait_job(http, a, "binary")
    deadline = time.monotonic() + 2
    while not http.get("/api/data/uart?after=0", headers=a).json()["items"] and time.monotonic() < deadline:
        time.sleep(.02)
    result = http.post("/api/recording/stop", headers=a).json()
    assert result["state"] == "completed"
    paths = list((root / "recordings").glob("*/串口.bin"))
    assert len(paths) == 1 and paths[0].read_bytes() == b"\x00\x01\xffAB"
    metadata = json.loads((paths[0].parent / "会话.json").read_text(encoding="utf-8"))
    assert metadata["state"] == "completed" and metadata["test_mode"] is True


def test_takeover_requires_observed_revision_and_blocks_old_operator(connected):
    """AI:显式交接校验版本并撤销原操作者写入。@param connected 夹具。@return 无。"""
    http, a, b, _, _ = connected
    assert http.post("/api/control/claim", headers=b, json={}).json()["error"]["code"] == "NOT_OWNER"
    state = http.get("/api/status", headers=b).json()
    body = {"takeover": True, "expected_revision": state["control"]["revision"], "expected_device_revision": state["device_state"]["revision"]}
    assert http.post("/api/control/claim", headers=b, json={**body, "expected_revision": -1}).json()["error"]["code"] == "STALE_STATE"
    assert http.post("/api/control/claim", headers=b, json=body).status_code == 200
    assert submit(http, a, "old", "power.select", {"source": "off"}).json()["error"]["code"] == "NOT_OWNER"


def test_validation_rejects_bool_integer_and_password_is_not_journaled(connected):
    """AI:严格参数避免隐式转换；Wi-Fi密码不进入任务日志。@param connected 夹具。@return 无。"""
    http, a, _, _, root = connected
    rejected = submit(http, a, "bad", "keys.run", {"steps": [{"mask": True, "duration_ms": 100}], "repeat": 1})
    assert rejected.status_code == 400
    submit(http, a, "wifi", "network.configure", {"ssid": "test", "password": "private-secret-123"})
    job = wait_job(http, a, "wifi")
    assert job["params"]["password"] == "[已隐藏]"
    assert b"private-secret-123" not in (root / "jobs.sqlite3").read_bytes()


def test_recording_directory_failure_is_reported_without_changing_outputs(connected):
    """AI:写盘目录不可用时明确失败，不覆盖文件或改变设备。@param connected 夹具。@return 无。"""
    http, a, _, _, root = connected
    (root / "recordings").write_text("preserve", encoding="utf-8")
    response = http.post("/api/recording/start", headers=a)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "RECORDING_IO"
    assert (root / "recordings").read_text() == "preserve"
    assert http.get("/api/status", headers=a).json()["device_state"]["power"] == "off"


def test_orphan_recording_can_be_stopped_explicitly_without_taking_hardware(connected):
    """AI:失联操作者留下的本机记录可明确结束，不要求重连或接管硬件。@param connected 夹具。@return 无。"""
    http, a, b, device, _ = connected
    assert http.post("/api/recording/start", headers=a).status_code == 200
    device.fail_next = "CONNECTION_ERROR"
    deadline = time.monotonic() + 2
    while http.get("/api/status", headers=a).json()["connected"] and time.monotonic() < deadline:
        time.sleep(.02)
    http.delete("/api/sessions/current", headers=a)
    assert http.post("/api/recording/stop", headers=b).status_code == 409
    state = http.get("/api/status", headers=b).json()
    result = http.post("/api/recording/stop", headers=b, json={"takeover": True, "expected_revision": state["control"]["revision"]})
    assert result.json()["state"] == "completed"
    assert http.get("/api/status", headers=b).json()["control"]["owner"]["name"] == "操作者"
