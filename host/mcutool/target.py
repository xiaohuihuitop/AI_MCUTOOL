"""AI:共享后台独占一个调试接口，烧录结果与随后的 RTT 采集分别保留。"""
import asyncio
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
import re
import threading
import time

from .data import History
from .errors import ToolError
from .target_image import Image, inspect_image, profile_for
from .target_rtt import RttReader


def swd_state(info: dict, board: dict, connection: dict) -> dict:
    """AI:两种连接共用电平、供电与身份条件。@param info 握手身份。@param board 最新状态。@param connection 工具连接。@return 已核对的调试口状态。"""
    if connection.get("kind") not in ("usb", "http"):
        raise ToolError("INVALID_CONNECTION", "请通过 USB 或 Wi-Fi 连接工具板")
    if info.get("hardware_revision") != "A3.4" or "swd.configure" not in info["capabilities"]:
        raise ToolError("METHOD_NOT_FOUND", "当前工具板未提供 SWIO 调试口控制")
    config = info.get("swd")
    state = board.get("swd")
    if (not isinstance(config, dict) or not isinstance(config.get("serial"), str)
            or not re.fullmatch("[0-9A-F]{12}", config["serial"]) or info["device_id"] != "MCUTOOL-" + config["serial"]
            or not isinstance(config.get("levels_mv"), list)
            or board.get("device_id") != info["device_id"] or board.get("boot_id") != info["boot_id"]
            or not isinstance(state, dict) or type(state.get("revision")) is not int
            or not 0 <= state["revision"] <= 0xffffffff
            or type(state.get("voltage_mv")) is not int or state["voltage_mv"] not in (0, 1800, 3300, 5000)
            or any(type(state.get(k)) is not bool for k in ("supply", "ready", "dap_active", "can_enable"))):
        raise ToolError("INVALID_SWD", "工具板身份或调试口状态不完整，未执行操作")
    return state


class Target:
    """AI:后台唯一的烧录与接收任务。仅保存已解析镜像，原始上传内容不写入磁盘或任务库。"""

    def __init__(self, runtime, probe_factory=None, loader_factory=None):
        """AI:初始化共享状态。@param runtime 所属后台。@param probe_factory 测试探针。@param loader_factory 测试加载器。@return 无。"""
        self.runtime = runtime
        self.probe_factory, self.loader_factory = probe_factory, loader_factory
        self.images: OrderedDict[str, Image] = OrderedDict()
        self.history = History(4096)
        self.status = {"stage": "idle", "active": False}
        self.task = None
        self.interrupt = threading.Event()
        self.lost = False
        self.checking = asyncio.Lock()

    async def check(self, target: str) -> dict:
        """AI:后台空闲时执行无硬件自检。@param target 明确选择的型号。@return 运行库和算法信息。"""
        if self.status["active"] or self.checking.locked():
            raise ToolError("BUSY", "请等待当前调试操作或环境检查结束")
        profile = profile_for(target)
        if not profile.available():
            raise ToolError("PACK_MISSING", f"缺少芯片包 {profile.pack} 或对应的主 Flash 算法")

        def check_local():
            """AI:在工作线程导入运行库，避免首次加载阻塞测量。@return 本机自检结果。"""
            from .target_probe import check_environment
            return check_environment(profile)

        async with self.checking:
            try:
                return await asyncio.to_thread(check_local)
            except ToolError:
                raise
            except Exception as exc:
                raise ToolError("PROBE_SETUP", "调试运行库或芯片包加载失败，请检查安装文件和芯片包版本") from exc

    async def prepare(self, token: str, target: str, filename: str, raw: bytes) -> dict:
        """AI:会话内预览同一份不可变镜像。@param token 会话。@param target 型号。@param filename 文件名。@param raw 原始内容。@return 镜像摘要。"""
        image = await asyncio.to_thread(inspect_image, target, filename, raw)
        self.runtime.session(token)
        self.images[token] = image
        self.images.move_to_end(token)
        while len(self.images) > 4:
            self.images.popitem(last=False)
        return image.summary()

    def guard(self, method: str, token: str, params: dict, board: dict) -> Image | None:
        """AI:在操作锁内复核接线选择、板端状态和镜像。@param method 操作。@param token 会话。@param params 已验证的参数。@param board 刚回读的状态。@return 所选镜像或空。"""
        runtime = self.runtime
        info = runtime.info
        state = swd_state(info, board, runtime.connection)
        if (params["device_id"] != info["device_id"] or params["boot_id"] != info["boot_id"]
                or params["swd_revision"] != state["revision"]):
            raise ToolError("STALE_STATE", "工具板、启动或调试口状态已变化，请重新确认")
        wireless = runtime.connection["kind"] == "http"
        if wireless and "network" in runtime.active_jobs.values():
            raise ToolError("BUSY", "Wi-Fi 正在切换网络，请等待连接稳定后再操作")
        if (self.status["active"] or state["dap_active"] or "power" in runtime.active_jobs.values()
                or board.get("power_switching") or board.get("charge_cycle_id") or board.get("output_sequence_id")):
            raise ToolError("BUSY", "调试口或供电时序正在使用，请先结束当前操作")
        if board.get("controller_active") is not True or board.get("controller") != runtime.controller[:8]:
            raise ToolError("NOT_OWNER", "工具板操作权已变化，请重新核对")
        config = info["swd"]
        if method == "swd.configure":
            voltage = params["voltage_mv"]
            if voltage:
                if state["voltage_mv"] or state["supply"] or state["ready"] or not state["can_enable"]:
                    raise ToolError("BUSY", "请先关闭调试口并确认放电完成，再选档")
                if voltage not in config["levels_mv"] or (params["supply"] and config.get("vcc_supported") is not True):
                    raise ToolError("INVALID_SWD", "工具板未开放所选调试电平或 VCC 输出")
                if params["supply"] and (board.get("power") != "off" or board.get("charge") is not False):
                    raise ToolError("POWER_CONFLICT", "使用调试口供电前，请关闭主供电和充电通路，断开目标的其他电源")
            return None
        # AI:配置调试口只需要设备控制通道，读写目标必须明确支持本次连接的数据通道。
        if wireless and "swd.dap" not in info["capabilities"]:
            raise ToolError("METHOD_NOT_FOUND", "工具板支持 Wi-Fi 控制调试口，未提供无线烧录和 RTT")
        if not wireless and "cmsis-dap.v2" not in info["capabilities"]:
            raise ToolError("METHOD_NOT_FOUND", "工具板未提供 USB 烧录和 RTT")
        if not state["ready"] or state["can_enable"] or not state["voltage_mv"] or state["voltage_mv"] not in config["levels_mv"]:
            raise ToolError("SWD_DISABLED", "请先确认调试电平和供电方式，启用调试口")
        if self.checking.locked():
            raise ToolError("BUSY", "请等待本机调试环境检查结束")
        if state.get("target") != params["target"] or state["voltage_mv"] not in profile_for(params["target"]).levels_mv:
            raise ToolError("STALE_STATE", "已启用的调试口与所选型号不一致，请关闭后重新核对")
        if state["supply"] and (config.get("vcc_supported") is not True or board.get("power") != "off"
                                or board.get("charge") is not False):
            raise ToolError("POWER_CONFLICT", "调试口与其他供电状态冲突，请先检查实际接线")
        if not isinstance(config.get("clocks_hz"), list) or params["hz"] not in config["clocks_hz"]:
            raise ToolError("INVALID_CLOCK", "工具板未声明所选时钟档位")
        if runtime.test_mode and not self.probe_factory:
            raise ToolError("TEST_DEVICE_REFUSED", "测试后台不能打开物理调试接口")
        if method == "target.flash":
            image = self.images.get(token)
            if not image or image.profile.name != params["target"] or image.sha256 != params["sha256"]:
                raise ToolError("STALE_IMAGE", "预览文件已变化或不属于当前会话，请重新选择文件")
            return image
        return None

    def start(self, record: dict, image: Image | None):
        """AI:持久化受理后启动唯一工作任务。@param record 已落盘的任务。@param image 已确认的程序或空。@return 无。"""
        params = record["params"]
        self.lost = False
        self.interrupt.clear()
        port = self.runtime.device_state["swd"]
        self.status = {"stage": "connecting", "active": True, "percent": 0, "received": 0,
                       "request_id": record["request_id"], "device_id": record["device_id"], "boot_id": record["boot_id"],
                       "voltage_mv": port["voltage_mv"], "supply": port["supply"], "transport": record["transport"],
                       "actor": record["actor"],
                       "target": params["target"], "hz": params["hz"], "rtt": params["rtt"],
                       "swd_revision": params["swd_revision"], "after": self.history.sequence, "next": self.history.sequence,
                       "image": image.summary() if image else None, "started_at": time.time()}
        self.task = asyncio.create_task(self._run(record, image, self.runtime.info["swd"]["serial"]))

    def stop(self, token: str, request_id: str):
        """AI:只停止明确选中的上行接收，不能中断擦写。@param token 持权会话。@param request_id 启动任务号。@return 当前阶段。"""
        self.runtime.require_owner(token)
        if self.status.get("request_id") != request_id or self.status["stage"] not in ("listening", "stopping"):
            raise ToolError("STALE_STATE", "这次 RTT 接收已结束或发生变化，请刷新状态")
        self.interrupt.set()
        self.status["stage"] = "stopping"
        return dict(self.status)

    def link_lost(self):
        """AI:停止对失联或已换板设备发起后续操作。@return 无，不重放命令。"""
        if self.status["active"]:
            self.lost = True
            self.interrupt.set()

    def observe(self, board: dict):
        """AI:用每次回读复核调试条件，不能只依据修订号。@param board 板端最新状态。@return 无，失配时终止调试。"""
        if not self.status["active"]:
            return
        try:
            port = swd_state(self.runtime.info, board, self.runtime.connection)
        except ToolError:
            self.link_lost()
            return
        # AI:连接期间 dap_active 可变化，但型号、供电和电平必须保持用户确认时的状态。
        if (not port["ready"] or port["can_enable"] or port["revision"] != self.status["swd_revision"]
                or any(port.get(k) != self.status[k] for k in ("target", "voltage_mv", "supply"))
                or board.get("controller_active") is not True or board.get("controller") != self.runtime.controller[:8]
                or (port["supply"] and (board.get("power") != "off" or board.get("charge") is not False))):
            self.link_lost()

    def _require_link(self):
        """AI:在可能改变目标状态的阶段之间检查控制口。@return 无，失联时立即终止。"""
        if self.lost:
            raise ToolError("TARGET_LINK_LOST", "调试连接已中断，请核对目标状态，未自动重试")

    async def _wifi_request(self, packet: dict) -> dict:
        """AI:仅经当前设备的持权连接传送一批调试包。@param packet 会话、次序与帧。@return 已核对身份的整批响应。"""
        runtime, status = self.runtime, self.status
        async with runtime.connection_lock:
            self._require_link()
            if (not runtime.connected or not runtime.device_claimed or runtime.connection.get("kind") != "http"
                    or runtime.info["device_id"] != status["device_id"] or runtime.info["boot_id"] != status["boot_id"]):
                raise ToolError("TARGET_LINK_LOST", "无线连接或设备操作权已变化，未继续调试")
            identity = {"device_id":status["device_id"], "swd_revision":status["swd_revision"]}
            reply = await runtime._rpc("swd.dap", {**packet, **identity}, mutation=True)
            if (reply.get("device_id") != identity["device_id"] or type(reply.get("swd_revision")) is not int
                    or reply["swd_revision"] != identity["swd_revision"]):
                raise ToolError("STALE_STATE", "板号或调试口状态已变化，未继续调试")
            return reply

    def _open(self, stack, params, serial, loop):
        """AI:在探针线程使用本次明确选择的连接。@param stack 清理上下文。@param params 任务参数。@param serial 完整板号。@param loop 后台事件循环。@return 目标连接。"""
        from .target_probe import open_probe
        factory = self.probe_factory if self.runtime.test_mode else open_probe
        self._require_link()
        if self.status["transport"] == "http":
            from .target_wifi import WifiDap

            def exchange(packet):
                """AI:把请求交给原有鉴权与通信锁，不复制访问令牌。@param packet 单批数据。@return 设备回复。"""
                future = asyncio.run_coroutine_threadsafe(self._wifi_request(packet), loop)
                try:
                    # AI:最多等待前一条设备请求和本次请求，各 8 秒，另留调度余量。
                    return future.result(timeout=18)
                except TimeoutError as exc:
                    future.cancel()
                    raise ToolError("TARGET_LINK_LOST", "无线调试超时，请核对设备状态，未重发操作") from exc

            return stack.enter_context(factory(profile_for(params["target"]), serial, params["hz"], wifi=WifiDap(serial, exchange)))
        return stack.enter_context(factory(profile_for(params["target"]), serial, params["hz"]))

    def _program(self, session, image, loop):
        """AI:执行单次烧录，将进度限制到整百分比。@param session 探针连接。@param image 已确认镜像。@param loop 事件循环。@return 校验结论。"""
        from .target_probe import program
        previous = None

        def report(stage, percent):
            """AI:切换阶段时复核连接，写入中等待算法自身返回。@param stage 阶段。@param percent 进度。@return 无。"""
            nonlocal previous
            if previous is None or previous[0] != stage:
                self._require_link()
            if previous != (stage, percent):
                previous = (stage, percent)
                loop.call_soon_threadsafe(self.status.update, {"stage": stage, "percent": percent})

        loaders = {"loader_factory": self.loader_factory} if self.runtime.test_mode else {}
        return program(session, image, report, **loaders)

    async def _run(self, record: dict, image: Image | None, serial: str):
        """AI:烧录与紧随的 RTT 共用一次连接。@param record 任务。@param image 确认内容或空。@param serial 探针编号。@return 无，独立保留烧录证据。"""
        runtime, status = self.runtime, self.status
        rid, params = record["request_id"], record["params"]
        loop = asyncio.get_running_loop()
        started = time.monotonic()
        completed = False

        def finish(result):
            """AI:保存烧录或启动监听的终态，后续日志错误不能覆盖。@param result 已确认结果。@return 无。"""
            nonlocal completed
            job = runtime.jobs.update(rid, state="succeeded", result=result, finished_at=time.time())
            completed = True
            runtime.active_jobs.pop(rid, None)
            runtime._event("command_finished", "被测设备操作已完成", job=job)

        try:
            runtime.jobs.update(rid, state="running")
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="mcutool-swd") as executor:
                async def call(fn, *args):
                    """AI:所有探针操作及关闭固定在同一线程。@param fn 同步操作。@param args 参数。@return 操作结果。"""
                    self._require_link()
                    return await loop.run_in_executor(executor, fn, *args)

                stack = ExitStack()
                try:
                    session = await call(self._open, stack, params, serial, loop)
                    if image:
                        result = await call(self._program, session, image, loop)
                        self._require_link()
                        status["flash"] = {**result, "elapsed_ms": round((time.monotonic()-started) * 1000)}
                        finish({**image.summary(), **status["flash"]})
                    rtt = params["rtt"]
                    if rtt is not None:
                        status.update(stage="locating", percent=0)
                        reader = await call(RttReader, session.target, profile_for(params["target"]), rtt["channel"], rtt["address"])
                        self._require_link()
                        status.update(address=reader.address, stage="listening", listening_at=time.time())
                        if not completed:
                            finish({"address": reader.address, "channel": rtt["channel"]})
                        runtime._event("rtt_started", "RTT 接收已开始", request_id=rid, channel=rtt["channel"])
                        while not self.interrupt.is_set():
                            data = await call(reader.read)
                            if data:
                                self.history.append({"data_hex": data.hex(), "request_id": rid, "channel": rtt["channel"],
                                                     "device_id": record["device_id"], "boot_id": record["boot_id"],
                                                     "received_at": time.time()})
                                status["received"] += len(data)
                                status["next"] = self.history.sequence
                            if len(data) < 4096:
                                await asyncio.sleep(.01)
                        self._require_link()
                finally:
                    await loop.run_in_executor(executor, stack.close)
            status.update(stage="stopped" if params["rtt"] else "done", percent=100)
            if params["rtt"]:
                runtime._event("rtt_stopped", "RTT 接收已停止", request_id=rid, received=status["received"])
        except Exception as exc:
            stage = status["stage"]
            error = exc if isinstance(exc, ToolError) else ToolError(
                "PROBE_ERROR", "调试通信中断，请核对连接、目标供电、芯片包和探针占用")
            unknown = (not completed and stage in ("halting", "writing", "verifying", "starting")
                       and error.code not in ("TARGET_HALT", "VERIFY_FAILED", "TARGET_START"))
            state = "unknown" if unknown else "failed"
            status.update(stage=state, error=error.as_dict(), failed_at=stage)
            if not completed:
                with suppress(ToolError):
                    runtime.jobs.update(rid, state=state, error=error.as_dict(), finished_at=time.time())
            runtime._event("target_error", error.message, request_id=rid, stage=stage)
        finally:
            runtime.active_jobs.pop(rid, None)
            status.update(active=False, finished_at=time.time())

    async def close(self):
        """AI:退出时结束监听，等待进行中的单次烧录收尾。@return 无。"""
        self.interrupt.set()
        if self.task:
            await self.task
