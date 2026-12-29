"""AI:网页、MCP和命令行共用的设备运行实例。"""
import asyncio
from contextlib import suppress
import hashlib
import os
from pathlib import Path
import re
import time
import uuid
from . import __version__
from .data import History, JobStore, Recorder
from .errors import ToolError
from .firmware_update import FirmwareUpdate, flash_application, usb_port
from .locking import ProcessLock
from .protocol import MEASUREMENT_BATCH, response_result, validate_telemetry
from .target import Target
from .transports import HttpTransport, UsbTransport, normalize_http_address
from .validation import READ_METHODS, RESOURCES, validate

CONNECTION_ERRORS = {"CONNECTION_ERROR", "FRAME_CRC", "FRAME_LIMIT", "FRAME_JSON", "PROTOCOL_MISMATCH", "DEVICE_RESTARTED"}
CHANNEL_COUNT = 6  # AI:固定采样顺序下，连续六条覆盖所有通道。
KEY_LOOP_CHUNK_MS = 600000  # AI:每轮持续按键仍遵守固件的单次最长时长。


class Runtime:
    """AI:持有一台工具的连接、公共状态、操作会话与数据。"""

    def __init__(self, data_dir: Path, *, transport_factory=None, test_mode=False, probe_factory=None, loader_factory=None):
        """AI:创建未连接后台。@param data_dir 数据目录。@param transport_factory 测试传输。@param test_mode 显式测试标识。
        @param probe_factory 测试探针。@param loader_factory 测试加载器。@return 无。
        """
        self.data_dir = data_dir.resolve()
        self.instance_id = uuid.uuid4().hex
        self.controller = uuid.uuid4().hex
        self.test_mode, self.transport_factory = test_mode, transport_factory
        self.transport = None
        self.device_lock = None
        self.connected = self.device_claimed = False
        self.info, self.device_state, self.connection = {}, {}, {}
        self.last_error = None
        self.last_state_at = self.last_data_at = 0.0
        self.sessions = {}
        self.owner = None
        self.control_revision = 0
        self.rpc_lock, self.operation_lock, self.connection_lock = asyncio.Lock(), asyncio.Lock(), asyncio.Lock()
        # AI:快速补读时要能容纳一整块 8192 条的板上缓存，仍受原有字节预算限制。
        self.histories = {"measurements": History(12000), "uart": History(2000), "events": History(1000)}
        self.latest = {}
        self.preview = History(300)
        self._reset_backlog()
        self.cursors = {"measurement_after": 0, "uart_after": 0, "event_after": 0}
        self.hardware_overflows = 0
        self.jobs = JobStore(self.data_dir / "jobs.sqlite3")
        self.recorder = Recorder(self.data_dir)
        self.active_jobs: dict[str, str] = {}
        self.swd_request: str | None = None  # AI:到下一次调试操作前，保留本次请求的受理号和最终结果。
        self.key_started: dict[str, asyncio.Event] = {}  # AI:板上动作编号就绪后，才能按原请求松开按键。
        self.key_finished = asyncio.Event()  # AI:释放后立即通知工作台，避免连续点按受常规刷新间隔限制。
        self.key_loop_stops: set[str] = set()
        self.job_tasks: set[asyncio.Task] = set()
        self.worker = None
        self.stopping = False
        self.closing = False
        self.firmware = FirmwareUpdate(self.data_dir)
        self.target = Target(self, probe_factory, loader_factory)

    async def start(self):
        """AI:启动独立采集调度。@return 无，不连接设备。"""
        self.worker = asyncio.create_task(self._poll())

    def attach(self, name: str, kind: str) -> dict:
        """AI:建立客户端会话。@param name 名称；kind 入口类型。@return 私有会话令牌及公开标识。"""
        if self.stopping or self.closing:
            raise ToolError("RUNTIME_STOPPING", "后台正在退出，请等待清理完成后重新启动")
        if not name or len(name) > 80 or kind not in ("web", "mcp", "cli", "desktop"):
            raise ToolError("INVALID_PARAMS", "客户端名称或类型不合法")
        token = uuid.uuid4().hex
        public_id = uuid.uuid4().hex[:8]
        self.sessions[token] = {"id": public_id, "name": name, "kind": kind, "deadline": time.monotonic() + 60}
        return {"session_id": token, "client_id": public_id, "ttl_ms": 60000, "instance_id": self.instance_id}

    def session(self, token: str) -> dict:
        """AI:验证会话活性。@param token 私有会话。@return 会话，不自动续约。"""
        if self.stopping or self.closing:
            raise ToolError("RUNTIME_STOPPING", "后台正在退出，不再接受新的客户端操作")
        session = self.sessions.get(token)
        if not session or session["deadline"] <= time.monotonic():
            raise ToolError("SESSION_EXPIRED", "客户端会话已失效，请重新连接后台；已接受动作不会取消")
        return session

    def heartbeat(self, token: str) -> dict:
        """AI:续约当前有效客户端。@param token 私有会话。@return 剩余期限。"""
        self.session(token)["deadline"] = time.monotonic() + 60
        return {"ttl_ms": 60000}

    def detach(self, token: str) -> dict:
        """AI:只退出本客户端。@param token 私有会话。@return 退出结果。"""
        if token in self.sessions:
            self.sessions[token]["deadline"] = 0
            self.target.images.pop(token, None)
        return {"detached": True, "outputs_changed": False}

    def require_owner(self, token: str):
        """AI:所有修改操作检查当前客户端。@param token 会话。@return 无。"""
        self.session(token)
        if self.owner != token:
            raise ToolError("NOT_OWNER", "先取得操作权；其他客户端仍可查看数据")

    def _event(self, name: str, detail: str, **facts):
        """AI:统一保存后台事件。@param name 类型；detail 说明；facts 附加事实。@return 无。"""
        item = self.histories["events"].append({"source": "host", "name": name, "detail": detail,
                                              "received_at": time.time(), **facts})
        self.recorder.emit("events", item)

    async def _rpc(self, method: str, params=None, *, request_id=None, mutation=False) -> dict:
        """AI:一次设备调用，不重放。@param method 方法；params 参数；request_id 编号；mutation 写操作标记。@return 结果。"""
        async with self.rpc_lock:
            if not self.connected or self.transport is None:
                raise ToolError("NOT_CONNECTED", "工具未连接")
            message = {"v": 1, "id": request_id or uuid.uuid4().hex, "method": method, "params": params or {}}
            if mutation:
                message.update(boot_id=self.info["boot_id"], controller=self.controller)
            response = await self.transport.request(message)
            if isinstance(response, dict) and response.get("boot_id") != self.info.get("boot_id"):
                raise ToolError("DEVICE_RESTARTED", "工具已重启，旧动作和缓存不能视为仍有效")
            result, _ = response_result(response, message["id"])
            return result

    async def connect(self, token: str, spec: dict) -> dict:
        """AI:显式连接所选设备。@param token 客户端；spec 连接方式与地址。@return 已验证身份。"""
        self.session(token)
        async with self.operation_lock, self.connection_lock:
            self.session(token)
            self.check_firmware_idle()
            if self.connected:
                raise ToolError("ALREADY_CONNECTED", "已有工具连接，请使用共享状态；更换设备前明确断开")
            if self.active_jobs or self.target.status["active"]:
                raise ToolError("BUSY", "任务仍在收尾，不能更换连接")
            return await self._connect_locked(spec)

    async def _connect_locked(self, spec: dict, reserved_lock=None) -> dict:
        """AI:在连接锁内握手并建立新数据段。@param spec 明确选择的连接。@param reserved_lock 升级中的设备锁。@return 已核对的设备状态。"""
        transport = None
        acquired = None
        try:
            if spec["kind"] == "http":
                spec = {**spec, "address": normalize_http_address(spec["address"])}
            if self.transport_factory:
                transport = self.transport_factory(spec)
            elif spec["kind"] == "usb":
                transport = await asyncio.to_thread(UsbTransport, spec["port"])
            elif spec["kind"] == "http":
                transport = HttpTransport(spec["address"], spec["token"])
            else:
                raise ToolError("INVALID_PARAMS", "选择USB或Wi-Fi连接")
            request_id = uuid.uuid4().hex
            response = await transport.request({"v": 1, "id": request_id, "method": "device.info", "params": {}})
            info, boot = response_result(response, request_id)
            if info.get("protocol_version") != 1 or not isinstance(info.get("device_id"), str) or not info["device_id"] or info.get("boot_id") != boot or not isinstance(info.get("capabilities"), list):
                raise ToolError("PROTOCOL_MISMATCH", "所选端口没有返回受支持的工具身份")
            if info.get("test_device") and not self.test_mode:
                raise ToolError("TEST_DEVICE_REFUSED", "生产后台拒绝测试设备，请使用明确的测试环境")
            expected = spec.get("expected_device_id")
            if expected and expected != info["device_id"]:
                raise ToolError("DEVICE_MISMATCH", "连接的设备身份与指定工具不一致")
            if reserved_lock is not None:
                acquired = reserved_lock
            elif not self.test_mode:
                key = hashlib.sha256(info["device_id"].encode()).hexdigest()
                acquired = ProcessLock(Path(os.environ["LOCALAPPDATA"]) / "MCU_TOOL" / "device-locks" / (key + ".lock"))
            previous_info = self.info
            same_boot = previous_info.get("device_id") == info["device_id"] and previous_info.get("boot_id") == boot
            self.transport, self.device_lock, self.info = transport, acquired, info
            self.connected, self.device_claimed = True, False
            self.connection = {k: v for k, v in spec.items() if k in ("kind", "port", "address")}
            if not same_boot:
                self.cursors = {"measurement_after": 0, "uart_after": 0, "event_after": 0}
                self.hardware_overflows = 0
                if previous_info:
                    self._event("device_segment_changed", "设备或启动已变化，旧启动尚未传出的缓存无法确认恢复", previous_device=previous_info.get("device_id"), previous_boot=previous_info.get("boot_id"), device_id=info["device_id"], boot_id=boot)
            self.last_error = None
            self.device_state = await self._rpc("device.status")
            self.last_state_at = time.monotonic()
            self.latest.clear()
            self._reset_backlog()
            self.owner = None
            self.control_revision += 1
            self._event("connected", "工具已连接，尚未取得操作权", device_id=info["device_id"], boot_id=boot)
            return self.snapshot()
        except BaseException:
            self.connected = False
            self.transport = None
            if transport:
                await transport.close()
            if acquired and acquired is not reserved_lock:
                acquired.close()
            self.device_lock = None
            raise

    async def _lost(self, error: ToolError, transport=None):
        """AI:关闭出现故障的通信。@param error 原错误；transport 轮询失败时对应的连接。@return 无。"""
        async with self.connection_lock:
            if not self.connected or (transport is not None and self.transport is not transport):
                return
            self.connected = self.device_claimed = False
            self.target.link_lost()
            self.last_error = error.as_dict()
            self.control_revision += 1
            self._event("connection_lost", error.message, error=error.as_dict())
            if self.transport:
                await self.transport.close()
                self.transport = None
            if self.device_lock:
                self.device_lock.close()
                self.device_lock = None

    async def claim(self, token: str, *, takeover=False, expected_revision=None, expected_device_revision=None):
        """AI:取得操作权或显式接管。@param token 客户端；takeover 接管；expected_revision 后台版本；expected_device_revision 设备版本。@return 状态。"""
        self.session(token)
        async with self.operation_lock:
            self.session(token)
            if not self.connected:
                raise ToolError("NOT_CONNECTED", "先连接工具")
            if self.owner == token and self.device_claimed:
                return self.snapshot()
            if self.active_jobs:
                raise ToolError("BUSY", "有在途动作，不能交接操作权")
            if self.owner and not takeover:
                raise ToolError("NOT_OWNER", "操作权仍由原客户端持有，请核对状态后显式接管")
            if takeover:
                if expected_revision != self.control_revision:
                    raise ToolError("STALE_STATE", "后台状态已变化，请刷新后再接管")
                current = await self._rpc("device.status")
                if expected_device_revision != current.get("revision") or current.get("busy"):
                    raise ToolError("STALE_STATE", "设备状态已变化或仍有动作，请重新核对")
            else:
                current = self.device_state
            if not self.device_claimed:
                params = {"takeover": bool(takeover)}
                if takeover:
                    params["expected_revision"] = current["revision"]
                self.device_state = await self._rpc("control.claim", params, mutation=True)
                self.device_claimed = True
                self.last_state_at = time.monotonic()
            self.owner = token
            self.control_revision += 1
            self._event("control_claimed", "操作权已交接", actor=self.sessions[token]["name"])
            return self.snapshot()

    async def release(self, token: str):
        """AI:显式释放操作权，输出保持。@param token 持有会话。@return 状态。"""
        async with self.operation_lock:
            self.require_owner(token)
            self.check_swd_idle(leaving=True)
            if self.active_jobs:
                raise ToolError("BUSY", "等待在途动作结束后再释放操作权")
            if self.device_claimed and self.connected:
                self.device_state = await self._rpc("control.release", mutation=True)
                self.last_state_at = time.monotonic()
                self.device_claimed = False
            self.owner = None
            self.control_revision += 1
            self._event("control_released", "操作权已释放，输出保持")
            return self.snapshot()

    async def disconnect(self, token: str):
        """AI:明确断开设备通信。@param token 请求会话。@return 状态，不关闭被测设备供电。"""
        async with self.operation_lock:
            self.session(token)
            self.check_firmware_idle()
            if self.owner:
                self.require_owner(token)
            self.check_swd_idle(leaving=True)
            if self.active_jobs:
                raise ToolError("BUSY", "动作正在执行，等待完成后断开")
            async with self.connection_lock:
                if self.connected and self.device_claimed:
                    await self._rpc("control.release", mutation=True)
                self.device_claimed = False
                async with self.rpc_lock:
                    if self.transport:
                        await self.transport.close()
                        self.transport = None
                    self.connected = False
                if self.device_lock:
                    self.device_lock.close()
                    self.device_lock = None
            self.owner = None
            self.control_revision += 1
            self._event("disconnected", "设备通信已断开，板上输出未改变")
            return self.snapshot()

    def check_swd_idle(self, *, leaving=False):
        """AI:保护正在使用的调试口。@param leaving 仅结束当前通信或交还操作权。@return 无，可能影响调试时拒绝。"""
        if self.target.status["active"] or "swd" in self.active_jobs.values():
            raise ToolError("BUSY", "请等待烧录结束并停止 RTT 接收")
        # AI:只读旁观者可以结束通信。持有板端操作权时两种连接都要先关闭调试口。
        if leaving and not self.device_claimed:
            return
        if self.connected and "swd.configure" in self.info.get("capabilities", []):
            swd = self.device_state.get("swd")
            if (not isinstance(swd, dict) or time.monotonic() - self.last_state_at > 3
                    or type(swd.get("voltage_mv")) is not int or swd["voltage_mv"] != 0
                    or swd.get("supply") is not False or swd.get("ready") is not False or swd.get("dap_active") is not False):
                raise ToolError("BUSY", "请先在“烧录与 RTT”中关闭 SWIO 调试口和对外供电")

    def check_firmware_idle(self):
        """AI:保护已受理的写入和重连。@return 无，升级占用时拒绝更换设备或退出。"""
        if self.firmware.status["phase"] in ("installing", "reconnecting"):
            raise ToolError("BUSY", "工具板正在升级或重连，请等待结果")

    def check_firmware_transport(self):
        """AI:现有升级器按 USB Serial/JTAG 的固定设备标识重连，不能用于复合 USB。@return 无，未适配时拒绝。"""
        if self.connected and self.info.get("hardware_revision") == "A3.4":
            raise ToolError("FIRMWARE_UNSUPPORTED", "A3.4 工具板自身升级尚未开放，可单独使用目标烧录")

    async def prepare_firmware(self, token: str, retry: bool):
        """AI:为工作台当前设备准备正式包。@param token 会话。@param retry 明确复查。@return 当前阶段。"""
        async with self.operation_lock:
            self.session(token)
            self.check_firmware_idle()
            self.check_firmware_transport()
            if not self.connected or self.test_mode or self.info.get("test_device"):
                raise ToolError("NOT_CONNECTED", "请先连接实际工具板")
            self.firmware.prepare(self.info, retry=retry)
            return self.firmware.status

    async def install_firmware(self, token: str, device_id: str, boot_id: str, version: str):
        """AI:验证用户选择并交给独占写入任务。@param token 操作者。@param device_id 板号。@param boot_id 启动编号。@param version 目标版本。@return 已受理的升级状态。"""
        async with self.operation_lock, self.connection_lock:
            self.require_owner(token)
            update = self.firmware
            self.check_firmware_transport()
            self.check_swd_idle()
            if self.test_mode or not self.connected or not self.device_claimed or self.connection.get("kind") != "usb":
                raise ToolError("INVALID_CONNECTION", "请通过 USB 连接工具板并取得操作权")
            target = update.status.get("target", {})
            prepared = update.status.get("version") if update.status["phase"] == "ready" else None
            if update.status["phase"] == "failed":
                prepared = update.status.get("cached_version")
            if (not prepared or prepared != version
                    or (self.info["device_id"], self.info["boot_id"]) != (device_id, boot_id)
                    or any(self.info.get(key) != value for key, value in target.items())):
                raise ToolError("STALE_STATE", "设备或固件包已变化，请重新检查")
            if self.active_jobs or self.recorder.state in ("recording", "stopping"):
                raise ToolError("BUSY", "请先结束动作和记录")
            try:
                images = update.images(self.info, version)
            except Exception as exc:
                update.status = {"phase": "failed", "target": target, "message": f"缓存校验失败：{exc}"}
                raise ToolError("INVALID_PACKAGE", update.status["message"]) from exc
            # AI:续约由板端核对当前启动和控制者，返回同次请求的实际输出状态。
            board = await self._renew_control()
            if (board["busy"] or board["power"] != "off" or board["charge"] or board["keys_mask"]
                    or board["uart"]["tx_enabled"] or board["uart"]["tx_draining"]):
                raise ToolError("BUSY", "请先关闭供电、充电、按键和串口发送，再升级")
            self.require_owner(token)
            port = self.connection["port"]
            reserved = self.device_lock
            async with self.rpc_lock:
                await self.transport.close()
                self.transport = self.device_lock = self.owner = None
                self.connected = self.device_claimed = False
            self.control_revision += 1
            update.status = {"phase": "installing", "target": target, "version": version}
            update.task = asyncio.create_task(self._flash_and_reconnect(port, target, version, images, reserved))
            return update.status

    async def _flash_and_reconnect(self, port, target, version, images, reserved):
        """AI:写入一次并等原板重启，独立于页面生命周期。@param port 原 USB 口。@param target 旧身份。@param version 目标版本。@param images 已验证镜像。@param reserved 设备锁。@return 无，终态进入共享快照。"""
        status = self.firmware.status
        try:
            await asyncio.to_thread(flash_application, port, target["device_id"], *images)
            status.update(phase="reconnecting")
            deadline = time.monotonic() + 25
            while True:
                await asyncio.sleep(0.5)
                try:
                    current_port = await asyncio.to_thread(usb_port, target["device_id"])
                    if current_port is None:
                        raise ToolError("PORT_BUSY", "等待原工具板的 USB 端口重新出现")
                    spec = {"kind": "usb", "port": current_port, "expected_device_id": target["device_id"]}
                    async with self.operation_lock, self.connection_lock:
                        await self._connect_locked(spec, reserved)
                    reserved = None
                    break
                except ToolError as exc:
                    if exc.code not in ("PORT_BUSY", "CONNECTION_ERROR") or time.monotonic() >= deadline:
                        raise
            status["new_boot_id"] = self.info["boot_id"]
            if (self.info["boot_id"] == target["boot_id"] or self.info["firmware_version"] != version
                    or self.info["hardware_revision"] != target["hardware_revision"]):
                raise ValueError("回读的启动编号、硬件修订或固件版本不符")
            status.update(phase="succeeded")
            self._event("firmware_updated", "工具板升级完成并已重连", device_id=target["device_id"], version=version)
        except Exception as exc:
            stage = "固件已写入并校验，重连回读失败" if status["phase"] == "reconnecting" else "升级未完成"
            status.update(phase="failed", message=f"{stage}：{exc}")
            self._event("firmware_update_failed", status["message"], device_id=target["device_id"])
        finally:
            if reserved:
                reserved.close()

    async def read_device(self, token: str, method: str, params: dict):
        """AI:执行声明过的只读查询。@param token 客户端；method 方法；params 参数。@return 结果。"""
        self.session(token)
        validate(method, params)
        if method not in READ_METHODS:
            raise ToolError("READ_ONLY", "写操作必须通过任务入口")
        return await self._rpc(method, params)

    async def command(self, token: str, request_id: str, method: str, params: dict) -> dict:
        """AI:先持久化再提交操作。@param token 客户端；request_id 编号；method 方法；params 参数。@return 可追踪任务。"""
        validate(method, params)
        if method not in RESOURCES or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", request_id):
            raise ToolError("INVALID_PARAMS", "写操作名称或请求编号不合法")
        async with self.operation_lock:
            self.require_owner(token)
            if not self.connected or not self.device_claimed:
                raise ToolError("NOT_CONNECTED", "设备未连接或未取得设备操作权")
            fingerprint = self.jobs.fingerprint(method, params, self.info["device_id"])
            existing = self.jobs.existing(request_id, fingerprint)
            if existing:
                return existing
            if method in ("charge.run", "charge.cancel", "outputs.run", "outputs.cancel") and method not in self.info["capabilities"]:
                raise ToolError("METHOD_NOT_FOUND", f"当前固件未提供板上命令 {method}")
            resource = RESOURCES[method]
            if method == "keys.stop" and params["request_id"] not in self.key_started:
                raise ToolError("NOT_FOUND", "该按键操作已结束或不存在")
            if resource != "cancel" and resource in self.active_jobs.values():
                raise ToolError("BUSY", "该功能仍有在途动作，未排队新操作")
            if (method in ("power.select", "charge.set", "charge.run", "outputs.run")
                    or (resource == "network" and self.connection["kind"] == "http")):
                self.check_swd_idle()
            image = None
            if resource == "swd":
                self.check_firmware_idle()
                async with self.connection_lock:
                    board = await self._rpc("device.status")
                    self.require_owner(token)
                    image = self.target.guard(method, token, params, board)
                    self.device_state, self.last_state_at = board, time.monotonic()
            record = self.jobs.accept(request_id, fingerprint, {
                "method": method, "params": {k: ("[已隐藏]" if k == "password" else v) for k, v in params.items()},
                **({"transport": self.connection["kind"]} if resource == "swd" else {}),
                "device_id": self.info["device_id"], "boot_id": self.info["boot_id"],
                "actor": self.sessions[token]["name"], "actor_id": self.sessions[token]["id"], "action_id": None})
            self.active_jobs[request_id] = resource
            if resource == "swd":
                self.swd_request = request_id
            if resource == "keys":
                self.key_started[request_id] = asyncio.Event()
            self._event("command_accepted", "操作请求已记录", job=record)
            if method in ("target.flash", "target.rtt"):
                self.target.start(record, image)
                return record
            task = asyncio.create_task(self._run_job(request_id, method, params))
            self.job_tasks.add(task)
            task.add_done_callback(self.job_tasks.discard)
            return record

    async def _run_job(self, request_id: str, method: str, params: dict):
        """AI:执行一次请求并追踪板上动作。@param request_id 编号；method 方法；params 参数。@return 无。"""
        confirmed_terminal = False
        try:
            self.jobs.update(request_id, state="running")
            if method == "keys.loop":
                result = await self._run_key_loop(request_id, params)
                state = result.pop("_state", "succeeded")
                record = self.jobs.update(request_id, state=state, result=result, finished_at=time.time())
                confirmed_terminal = True
                self._event("command_finished", "操作已取得执行结果", job=record)
                return
            if method == "action.cancel":
                self._mark_key_loop_stop(params["action_id"])
            if method == "keys.stop":
                result = await self._stop_keys(request_id, params["request_id"])
            else:
                result = await self._rpc(method, params, request_id=request_id, mutation=True)
            if method == "swd.configure":
                if (result.get("target") != params["target"] or type(result.get("voltage_mv")) is not int
                        or result["voltage_mv"] != params["voltage_mv"] or result.get("dap_active") is not False
                        or type(result.get("can_enable")) is not bool or (params["voltage_mv"] and result["can_enable"])
                        or result.get("supply") is not params["supply"] or result.get("ready") is not bool(params["voltage_mv"])
                        or type(result.get("revision")) is not int or result["revision"] == params["swd_revision"]):
                    raise ToolError("DEVICE_IO", "调试口状态未确认，请检查实际输出，未重发命令")
                self.device_state = {**self.device_state, "swd": result}
            if "action_id" in result:
                self.jobs.update(request_id, action_id=result["action_id"], result=result)
                if method == "keys.run":
                    self.key_started[request_id].set()
                while result.get("state") == "running":
                    await asyncio.sleep(0.05)
                    result = await self._rpc("action.get", {"action_id": result["action_id"]})
                state = "cancelled" if result.get("state") == "cancelled" and RESOURCES[method] != "cancel" else "succeeded"
            else:
                state = "succeeded"
            record = self.jobs.update(request_id, state=state, result=result, finished_at=time.time())
            confirmed_terminal = True
            self._event("command_finished", "操作已取得执行结果", job=record)
        except ToolError as exc:
            unknown = exc.code in CONNECTION_ERRORS | {"NOT_CONNECTED", "NOT_FOUND", "DEVICE_IO", "JOURNAL_ERROR"}
            try:
                record = self.jobs.update(request_id, state="unknown" if unknown else "failed", error=exc.as_dict(), finished_at=time.time())
                self._event("command_error", exc.message, job=record)
            except ToolError as journal_error:
                self.last_error = journal_error.as_dict()
                self._event("journal_error", journal_error.message, request_id=request_id)
            if exc.code in CONNECTION_ERRORS:
                await self._lost(exc)
        except asyncio.CancelledError:
            with suppress(ToolError):
                self.jobs.update(request_id, state="unknown", error={"code": "BACKEND_STOPPED", "message": "后台停止等待，板上动作未被取消"})
            raise
        except Exception as exc:
            self.last_error = {"code": "INTERNAL_ERROR", "message": f"操作处理异常：{type(exc).__name__}"}
            with suppress(ToolError):
                self.jobs.update(request_id, state="unknown", error=self.last_error)
        finally:
            if method == "swd.configure" and not confirmed_terminal:
                # AI:回执损坏时开关可能已动作。下一次有效状态到达前，不能按旧的关闭状态放行电源切换。
                self.device_state = {**self.device_state, "swd": None}
                self.last_state_at = 0
            self.active_jobs.pop(request_id, None)
            started = self.key_started.pop(request_id, None)
            if started:
                started.set()
            if started or method == "keys.stop":
                self.key_finished.set()
                self.key_finished = asyncio.Event()
        # AI:后续状态查询不能覆盖已经持久化的执行证据。
        if confirmed_terminal and self.connected:
            try:
                self.device_state = await self._rpc("device.status")
                self.last_state_at = time.monotonic()
            except ToolError as exc:
                self.last_error = exc.as_dict()
                self._event("state_refresh_failed", exc.message)
                if exc.code in CONNECTION_ERRORS:
                    await self._lost(exc)

    async def _stop_keys(self, request_id: str, target: str) -> dict:
        """AI:等待本次按键的板上编号后取消，不能误停下一次按键。@param request_id 停止请求编号。@param target 原按键请求编号。@return 板上取消结果或已结束的动作记录。"""
        started = self.key_started.get(target)
        # AI:持续循环换轮时会更换板上编号，不能使用上一轮的编号。
        while started and not started.is_set():
            await started.wait()
        job = self.jobs.get(target)
        if job["state"] in ("cancelled", "succeeded"):
            return job["result"]
        if target not in self.key_started or not job["action_id"]:
            raise ToolError("EVIDENCE_UNAVAILABLE", "未确认本次按键的执行结果，请核对工具板状态")
        if job["method"] == "keys.loop":
            self.key_loop_stops.add(target)
        return await self._rpc("action.cancel", {"action_id": job["action_id"]}, request_id=request_id, mutation=True)

    def _mark_key_loop_stop(self, action_id: int):
        """AI:按当前板上动作编号停止对应的后台无限循环。@param action_id 板上动作编号。@returns 无。"""
        for request_id in self.active_jobs:
            job = self.jobs.get(request_id)
            if job and job.get("method") == "keys.loop" and job.get("action_id") == action_id:
                self.key_loop_stops.add(request_id)

    async def _run_key_loop(self, request_id: str, params: dict) -> dict:
        """AI:按固件单次时长限制循环提交按键序列，直到取消或通信失败。@param request_id 原始任务编号。@param params 按键步骤。@returns 最后一轮执行证据及循环终态。"""
        steps = params["steps"]
        duration = sum(step["duration_ms"] for step in steps)
        chunk_repeat = max(1, min(1000, KEY_LOOP_CHUNK_MS // duration))
        round_number = 0
        last_result: dict = {}
        try:
            while request_id not in self.key_loop_stops:
                round_number += 1
                internal_id = f"{request_id[:32]}-loop-{round_number}"
                self.key_started[request_id].clear()
                result = await self._rpc("keys.run", {"steps": steps, "repeat": chunk_repeat},
                                         request_id=internal_id, mutation=True)
                last_result = result
                self.jobs.update(request_id, action_id=result["action_id"], result={**result, "round": round_number})
                self.key_started[request_id].set()
                while result.get("state") == "running":
                    await asyncio.sleep(0.05)
                    result = await self._rpc("action.get", {"action_id": result["action_id"]})
                last_result = result
                if result.get("state") == "cancelled":
                    return {**result, "_state": "cancelled", "round": round_number}
            return {**last_result, "_state": "cancelled", "round": round_number}
        finally:
            self.key_loop_stops.discard(request_id)

    async def reconcile(self, token: str, request_id: str):
        """AI:通过既有动作编号核对未知结果，不重发原操作。@param token 会话；request_id 任务。@return 当前证据。"""
        async with self.operation_lock:
            self.session(token)
            job = self.jobs.get(request_id)
            if not job:
                raise ToolError("NOT_FOUND", "任务不存在")
            if not self.connected or job["device_id"] != self.info.get("device_id") or job["boot_id"] != self.info.get("boot_id"):
                raise ToolError("EVIDENCE_UNAVAILABLE", "设备或启动标识不同，不能确认旧动作结果")
            if not job.get("action_id"):
                raise ToolError("EVIDENCE_UNAVAILABLE", "没有已确认的板上动作编号；不能通过重发操作判断结果")
            result = await self._rpc("action.get", {"action_id": job["action_id"]})
            state = result.get("state")
            if state in ("succeeded", "cancelled"):
                terminal = "succeeded" if state == "cancelled" and RESOURCES.get(job["method"]) == "cancel" else state
                return self.jobs.update(request_id, state=terminal, result=result, error=None)
            return {**job, "observed_action": result}

    def _device_time_us(self, now: float) -> int:
        """AI:从最近一次状态推算当前板端时间。@param now 本机单调秒数。@return 同一启动内的微秒数。"""
        return int((self.device_state.get("uptime_ms", 0) + (now - self.last_state_at) * 1000) * 1000)

    def _reset_backlog(self):
        """AI:结束当前补读，重置独立读取位置，不改动记录游标。@return 无。"""
        self.backlog_time_us = None
        self.preview_after = 0
        self.preview_upper = None
        self.next_preview_at = 0.0

    def _update_reading(self, record: dict):
        """AI:同次启动的晚到历史不能覆盖更新读数。@param record 已验证的样本。@return 无。"""
        channel = record["channel"]
        if channel not in self.latest or record["seq"] >= self.latest[channel]["seq"]:
            self.latest[channel] = record

    async def _read_latest(self, block: dict):
        """AI:从板端缓存独立读取新值，每轮至多额外发一次只读请求。@param block 已入库的顺序测量块。@return 无。"""
        now = time.monotonic()
        if now < self.next_preview_at:
            return
        if not self.preview_after:
            capacity = self.info["limits"]["measurement_records"]
            if type(capacity) is not int or not MEASUREMENT_BATCH <= capacity <= 9007199254740991 - block["next"]:
                raise ToolError("PROTOCOL_MISMATCH", "工具报告的测量缓存容量无效")
            # AI:发生覆盖时首条序号和容量能直接确定末尾。未满时在有界范围内逐轮二分定位。
            self.preview_upper = block["items"][0]["seq"] - 1 + capacity
            self.preview_after = block["next"]
            if block["lost"]:
                self.preview_after = self.preview_upper - CHANNEL_COUNT
                self.preview_upper = None
        after = self.preview_after
        if self.preview_upper is not None:
            after = (max(after, block["next"]) + self.preview_upper) // 2
        cursors = {**self.cursors, "measurement_after": after}
        packet = await self._rpc("telemetry.read", cursors)
        validate_telemetry(packet, cursors, self.info["boot_id"])
        preview = packet["measurements"]
        if self.preview_upper is not None:
            if preview["items"]:
                self.preview_after = preview["next"]
            else:
                self.preview_upper = after
            if self.preview_upper - self.preview_after <= MEASUREMENT_BATCH:
                # AI:从已确认存在的位置前移一轮，确保六个通道都有真实读数。
                self.preview_after -= CHANNEL_COUNT
                self.preview_upper = None
            return
        self.preview_after = preview["next"]
        self.next_preview_at = now + .1
        received = time.time()
        for item in preview["items"]:
            record = {**item, "device_id": self.info["device_id"], "received_at": received}
            self._update_reading(record)
            self.preview.append(record)

    def _ingest(self, packet: dict):
        """AI:采集源数据并分发给独立缓存及记录器。@param packet 设备数据包。@return 无。"""
        validate_telemetry(packet, self.cursors, self.info["boot_id"])
        received = time.time()
        for source, cursor_key in (("measurements", "measurement_after"), ("events", "event_after")):
            block = packet[source]
            if block.get("lost", 0):
                self._event("device_data_gap", "设备历史缓存发生覆盖", stream=source, lost=block["lost"])
            for item in block["items"]:
                record = self.histories[source].append({**item, "received_at": received, "device_id": self.info["device_id"], "boot_id": self.info["boot_id"]})
                self.recorder.emit(source, record)
                if source == "measurements":
                    self._update_reading(record)
            self.cursors[cursor_key] = block["next"]
        uart = packet["uart"]
        if uart.get("lost", 0):
            self._event("device_data_gap", "设备串口缓存发生覆盖", stream="uart", lost=uart["lost"])
        if uart.get("data_hex"):
            record = self.histories["uart"].append({**uart, "received_at": received, "device_id": self.info["device_id"], "boot_id": self.info["boot_id"]})
            self.recorder.emit("uart", record)
        overflows = uart.get("hardware_overflow_events", 0)
        if overflows > self.hardware_overflows:
            self._event("uart_hardware_gap", "UART硬件或驱动丢失数据，字节数量未知", events=overflows - self.hardware_overflows)
        self.hardware_overflows = overflows
        self.cursors["uart_after"] = uart["next"]
        self.last_data_at = received

    async def _renew_control(self):
        """AI:由板端核对持有者并续约。@return 当次板端状态，失去操作权时更新本地标记并抛出原错误。"""
        try:
            return await self._rpc("control.renew", mutation=True)
        except ToolError as exc:
            if exc.code in ("NOT_OWNER", "OWNER_EXPIRED"):
                self.device_claimed = False
                self.target.link_lost()
                self.control_revision += 1
                self._event("device_control_lost", "设备操作权已失效，请核对状态后显式取得操作权")
            raise

    async def _poll(self):
        """AI:持续采集不依赖网页或单次MCP调用。@return 无。"""
        last_status = last_renew = 0.0
        while not self.stopping:
            transport = self.transport
            try:
                async with self.connection_lock:
                    transport = self.transport
                    if not self.connected:
                        continue
                    now = time.monotonic()
                    if self.device_claimed and now - last_renew >= 15:
                        try:
                            await self._renew_control()
                        except ToolError as exc:
                            if exc.code not in ("NOT_OWNER", "OWNER_EXPIRED"):
                                raise
                        last_renew = now
                    if now - last_status >= 0.5:
                        self.device_state = await self._rpc("device.status")
                        self.target.observe(self.device_state)
                        self.last_state_at = time.monotonic()
                        last_status = now
                    packet = await self._rpc("telemetry.read", dict(self.cursors))
                    self._ingest(packet)
                    block = packet["measurements"]
                    rows = block["items"]
                    # AI:只有仍在推进的满批次才可能有积压，停采时空包不能触发加速。
                    if len(rows) == MEASUREMENT_BATCH and self._device_time_us(time.monotonic()) - rows[-1]["t_us"] > 1_000_000:
                        self.backlog_time_us = rows[-1]["t_us"]
                        await self._read_latest(block)
                    elif self.backlog_time_us is not None:
                        self._reset_backlog()
            except ToolError as exc:
                await self._lost(exc, transport)
            except (KeyError, TypeError, ValueError) as exc:
                await self._lost(ToolError("PROTOCOL_MISMATCH", f"设备数据结构不合法：{type(exc).__name__}"), transport)
            except Exception as exc:
                await self._lost(ToolError("INTERNAL_ERROR", f"采集处理异常，已停止设备通信：{type(exc).__name__}"), transport)
            finally:
                # AI:补读期间每批仍释放连接锁，给控制、记录和其他客户端留出调度时间。
                delay = .01 if self.backlog_time_us is not None else .04
                await asyncio.sleep(delay if self.connected else .2)

    def snapshot(self) -> dict:
        """AI:返回公共状态，不暴露令牌或控制秘密。@return 状态快照，未采集值不会补零。"""
        now, wall = time.monotonic(), time.time()
        # AI:长期运行只保留最近登记的 30 个离线客户端。在线会话和待交接的操作者始终保留。
        if len(self.sessions) > 30:
            expired = [key for key, row in self.sessions.items() if key != self.owner and row["deadline"] <= now]
            for key in expired[:-30]:
                self.sessions.pop(key)
                self.target.images.pop(key, None)
        clients = [{k: v for k, v in session.items() if k != "deadline"} | {"active": session["deadline"] > now}
                   for session in self.sessions.values()]
        owner = self.sessions.get(self.owner)
        device_time = self._device_time_us(now) if self.last_state_at else None
        lag = round((device_time - self.backlog_time_us) / 1000) if self.connected and self.backlog_time_us is not None else 0
        latest = {}
        for channel, item in self.latest.items():
            age = max(0, (wall - item["received_at"]) * 1000)
            if "t_us" in item and self.last_state_at:
                age = max(age, (device_time - item["t_us"]) / 1000)
            latest[channel] = {**item, "age_ms": round(age), "stale": not self.connected or age > 3000}
        jobs = self.jobs.recent(30)
        # AI:串口操作不能挤掉按键停止入口或烧录结果，尤其是完成后继续接收 RTT 时。
        for request_id in (*self.key_started, self.swd_request):
            if request_id and not any(job["request_id"] == request_id for job in jobs):
                jobs.append(self.jobs.get(request_id))
        return {"version": __version__, "instance_id": self.instance_id, "test_mode": self.test_mode, "stopping": self.stopping or self.closing,
                "connected": self.connected, "connection": self.connection, "device": self.info,
                "device_time_us": device_time, "measurement_lag_ms": lag,
                "device_state": self.device_state, "device_state_stale": not self.connected or now - self.last_state_at > 3000 / 1000,
                "control": {"owner": {k: v for k, v in owner.items() if k != "deadline"} if owner else None,
                            "owner_active": bool(owner and owner["deadline"] > now), "revision": self.control_revision, "device_claimed": self.device_claimed},
                "clients": clients, "latest": latest, "last_error": self.last_error, "firmware_update": dict(self.firmware.status),
                "target": dict(self.target.status), "recording": self.recorder.status(), "jobs": jobs, "last_data_at": self.last_data_at}

    def data(self, token: str, kind: str, after: int, limit: int):
        """AI:读取共享历史。@param token 会话；kind 数据类型；after 游标；limit 条数。@return 带后台身份的记录。"""
        self.session(token)
        # AI:RTT 由正在查看终端的客户端按需读取，不向每个测量页面推送大块日志。
        if kind == "rtt":
            return {**self.target.history.read(after, limit), "instance_id": self.instance_id}
        if kind not in self.histories:
            raise ToolError("INVALID_PARAMS", "未知数据类型")
        return {**self.histories[kind].read(after, limit), "instance_id": self.instance_id}

    async def recording_start(self, token: str):
        """AI:由当前操作者明确开始记录。@param token 会话。@return 状态。"""
        async with self.operation_lock:
            self.require_owner(token)
            if not self.connected:
                raise ToolError("NOT_CONNECTED", "先连接工具再开始记录")
            calibration = await self._rpc("calibration.get")
            return await self.recorder.start({"device": self.info, "connection": self.connection, "calibration": calibration, "runtime_version": __version__, "test_mode": self.test_mode})

    async def recording_stop(self, token: str, *, takeover=False, expected_revision=None):
        """AI:明确停止本机记录，不取得硬件写权。@param token 会话；takeover 是否明确结束无人记录；expected_revision 观测后台版本。@return 最终状态。"""
        async with self.operation_lock:
            self.session(token)
            if self.owner != token:
                owner = self.sessions.get(self.owner)
                if not takeover or expected_revision != self.control_revision or (owner and owner["deadline"] > time.monotonic()) or self.active_jobs:
                    raise ToolError("NOT_OWNER", "由当前操作者停止记录；原操作者离线后可核对状态并明确结束无人记录")
                self._event("orphan_recording_stop", "客户端明确停止无人持有的本机记录，未接管硬件操作权", actor=self.sessions[token]["name"])
            return await self.recorder.stop()

    async def prepare_shutdown(self, token: str, *, update=False, confirmation=""):
        """AI:检查全局退出条件并释放本后台写权。@param token 明确发起退出的客户端。@return 退出确认，不改变输出。"""
        async with self.operation_lock:
            session = self.session(token)
            # AI:桌面更新不能强停调试口，即使烧录已结束，仍可能在给目标供电或接收 RTT。
            self.check_swd_idle(leaving=not update)
            if update:
                if session["kind"] != "desktop":
                    raise ToolError("NOT_OWNER", "请从桌面工作台安装更新")
                pending = await self._finish_for_update(confirmation)
                if pending:
                    return pending
            else:
                self.check_firmware_idle()
                if self.active_jobs or self.recorder.state in ("recording", "stopping"):
                    raise ToolError("BUSY", "先等待动作结束并明确停止记录，再退出后台")
                if any(key != token and session["deadline"] > time.monotonic() for key, session in self.sessions.items()):
                    raise ToolError("CLIENTS_ACTIVE", "还有其他客户端在使用后台，请先让它们退出会话")
            # AI:等待设备释放期间就关闭客户端准入；失败只恢复入口，不停止采集任务。
            self.closing = True
            try:
                if self.connected and self.device_claimed:
                    await self._rpc("control.release", mutation=True)
                    self.device_claimed = False
            except BaseException:
                self.closing = False
                raise
            self.stopping = True
            self.owner = None
            self.control_revision += 1
            self._event("shutdown", "用户明确请求退出后台，输出保持")
            return {"shutdown_requested": True, "outputs_changed": False}

    async def _finish_for_update(self, confirmation: str):
        """AI:在操作锁内核对安装时的工作。@param confirmation 用户确认的活动指纹。@return 等待或确认信息，全部收尾后为空。"""
        fw = self.firmware.status
        writing = fw["phase"] in ("installing", "reconnecting")
        firmware_id = hashlib.sha256(repr((fw.get("target"), fw.get("version"))).encode()).hexdigest()
        if confirmation.startswith("fw-") and not writing:
            # AI:确认框打开期间也可能结束烧录，只有原目标已成功回读才放行。
            if fw["phase"] != "succeeded" or not confirmation.startswith("fw-" + firmware_id + "-"):
                raise ToolError("FIRMWARE_READBACK_FAILED", "原工具板的固件回读未确认，请先核对结果")
        recording = self.recorder.state in ("recording", "stopping")
        board = await self._rpc("device.status") if self.connected and not writing else {}
        jobs = sorted(self.active_jobs)
        if not (writing or recording or jobs or board.get("busy")):
            return None
        # AI:确认绑定实际任务、记录及板子。复用旧对话框不能停止后来启动的新工作。
        identity = (self.instance_id, jobs, str(self.recorder.path) if recording else None,
                    fw.get("target") if writing else None, fw.get("version") if writing else None,
                    self.info.get("boot_id"), board.get("charge_cycle_id"), board.get("output_sequence_id"))
        key = hashlib.sha256(repr(identity).encode()).hexdigest()
        if writing:
            key = "fw-" + firmware_id + "-" + key
        if confirmation != key:
            details = []
            if recording:
                details.append("当前波形记录将停止，已采集的数据会保存。")
            if jobs or board.get("busy"):
                details.append("正在执行板上动作。可取消动作将按原计划收尾，其余动作等待完成。")
            if writing:
                details.append("工具板正在升级，桌面会等固件写完、重连并读回版本后再安装。")
            return {"confirmation": key, "message": "".join(details)}
        if writing:
            return {"waiting_firmware": True}
        if recording:
            result = await self.recorder.stop()
            if result["state"] != "completed":
                raise ToolError("RECORDING_FAILED", "记录保存失败：" + str(result.get("error")))
        # AI:只向当前启动的已知动作编号发送对应取消命令。跟踪任务负责记录实际终态。
        cancel = {"keys.run": "action.cancel", "charge.run": "charge.cancel", "outputs.run": "outputs.cancel"}
        deadline = time.monotonic() + 4
        sent = set()
        while self.active_jobs and time.monotonic() < deadline:
            for request in list(self.active_jobs):
                job = self.jobs.get(request)
                if (job and job["method"] in cancel and job.get("action_id") and request not in sent
                        and self.device_claimed and self.info.get("boot_id") == job["boot_id"]):
                    action = await self._rpc("action.get", {"action_id": job["action_id"]})
                    if action.get("state") == "running":
                        await self._rpc(cancel[job["method"]], {"action_id": job["action_id"]}, mutation=True)
                    sent.add(request)
            if self.active_jobs:
                await asyncio.sleep(0.05)
        if self.active_jobs or (self.connected and (await self._rpc("device.status")).get("busy")):
            return {"waiting_actions": True}
        return None

    async def close(self):
        """AI:结束后台等待，保留未知结果，不向硬件发送复位或关闭输出。@return 无。"""
        await self.target.close()
        if self.firmware.task:
            if self.firmware.status["phase"] not in ("installing", "reconnecting"):
                self.firmware.task.cancel()
            await asyncio.gather(self.firmware.task, return_exceptions=True)
        self.stopping = True
        if self.worker:
            self.worker.cancel()
            with suppress(asyncio.CancelledError):
                await self.worker
        tasks = list(self.job_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.transport:
            await self.transport.close()
        if self.device_lock:
            self.device_lock.close()
        await self.recorder.stop()
        self.jobs.close()
