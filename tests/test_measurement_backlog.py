"""AI:用实际轮询和板端环形缓存语义验证读数、按序记录和掉线重连。"""
import asyncio
import json
import time

from mcutool.runtime import Runtime
from tests.support.device import TestDevice


def test_live_readings_do_not_skip_or_replay_the_recording(tmp_path):
    """AI:满缓存接入时先看到六路新值，两个观察者和文件仍按序收到历史。@param tmp_path 隔离目录。@return 无。"""
    async def run():
        """AI:在同一事件循环验证真实轮询及记录器。@return 无。"""
        board = TestDevice()
        board.started -= 180
        runtime = Runtime(tmp_path, transport_factory=lambda _: board, test_mode=True)
        owner, observer = [runtime.attach(name, "web")["session_id"] for name in ("电池", "四路")]
        try:
            await runtime.connect(owner, {"kind": "usb", "port": "fixture"})
            await runtime.recorder.start({})
            await runtime.start()
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                status = runtime.snapshot()
                if len(status["latest"]) == 6 and max(item["age_ms"] for item in status["latest"].values()) < 500:
                    break
                await asyncio.sleep(.02)
            latest = status["latest"]
            assert len(latest) == 6
            assert max(item["age_ms"] for item in latest.values()) < 500
            assert status["measurement_lag_ms"] > 100000
            first = runtime.data(owner, "measurements", 0, 12)
            assert runtime.data(observer, "measurements", 0, 12) == first
            assert first["items"][-1]["seq"] < min(item["seq"] for item in latest.values())
            await asyncio.sleep(.25)
            assert runtime.connected
            assert all(row["seq"] > latest[channel]["seq"] for channel, row in runtime.latest.items())
            gaps = [event for event in runtime.histories["events"].items if event["name"] == "device_data_gap"]
            assert len(gaps) == 1 and gaps[0]["lost"] == first["items"][0]["seq"] - 1
        finally:
            await runtime.close()
        rows = [json.loads(line) for line in (runtime.recorder.path / "测量.jsonl").read_text("utf-8").splitlines()]
        assert len(rows) > 12
        assert [row["seq"] for row in rows] == list(range(rows[0]["seq"], runtime.cursors["measurement_after"] + 1))

    asyncio.run(run())


def test_reconnect_reads_tail_without_rewinding_or_hiding_stopped_samples(tmp_path):
    """AI:同板重连时缓存未满，核对独立读取、停止采样及原始游标。@param tmp_path 隔离目录。@return 无。"""
    async def run():
        """AI:用同一块板的两次连接检查前后样本衔接。@return 无。"""
        board = TestDevice()
        runtime = Runtime(tmp_path, transport_factory=lambda _: board, test_mode=True)
        token = runtime.attach("接入", "web")["session_id"]
        spec = {"kind": "http", "address": "http://fixture", "token": "fixture"}
        try:
            await runtime.connect(token, spec)
            runtime._ingest(await runtime._rpc("telemetry.read", dict(runtime.cursors)))
            saved = runtime.cursors["measurement_after"]
            await runtime.disconnect(token)
            board.started -= 20
            await runtime.connect(token, spec)
            assert runtime.cursors["measurement_after"] == saved
            await runtime.start()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not runtime.preview.sequence:
                await asyncio.sleep(.01)
            assert runtime.preview.sequence and runtime.snapshot()["measurement_lag_ms"] > 0
            assert runtime.latest["battery_v"]["seq"] > runtime.cursors["measurement_after"]
            assert runtime.data(token, "measurements", saved, 1)["items"][0]["seq"] == saved + 1
            # AI:设备时钟继续推进，测量数据停止，通信仍能正常响应。
            board.tick = lambda: board.state.update(uptime_ms=25000)
            while time.monotonic() < deadline and runtime.cursors["measurement_after"] != len(board.samples):
                await asyncio.sleep(.02)
            assert runtime.cursors["measurement_after"] == len(board.samples)
            await asyncio.sleep(.6)
            status = runtime.snapshot()
            assert status["connected"] and not status["device_state_stale"]
            assert status["measurement_lag_ms"] == 0
            assert all(item["stale"] for item in status["latest"].values())
        finally:
            await runtime.close()

    asyncio.run(run())
