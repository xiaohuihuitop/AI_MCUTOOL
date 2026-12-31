"""AI:同一 Wi-Fi 控制会话上的有界 CMSIS-DAP 数据通道，只在探针工作线程使用。"""
from collections import deque
import re
import uuid

from pyocd.probe.pydapaccess.interface.interface import Interface

from .errors import ToolError


class WifiDap(Interface):
    """AI:把 pyOCD 已排队的请求按顺序合并，在首次读取时交给已配对的工具板。"""

    def __init__(self, serial: str, exchange):
        """AI:创建单次会话。@param serial 已核对板号。@param exchange 共享后台的单次请求函数。@return 无。"""
        super().__init__()
        self.serial_number = serial
        self.vendor_name, self.product_name = "MCU TOOL", "SWIO Wi-Fi"
        self.exchange = exchange
        self.link = uuid.uuid4().hex
        self.step = 0
        self.closed = True
        self.failed = False
        self.pending: list[bytes] = []
        self.replies: deque[bytes] = deque()

    @property
    def is_bulk(self):
        """AI:使用 CMSIS-DAP v2 的原始帧格式。@return 不带 HID 报告头。"""
        return True

    def set_packet_count(self, count):
        """AI:限制单批包数。@param count 工具板声明的队列深度。@return 无，超出协议即拒绝。"""
        if type(count) is not int or not 1 <= count <= 8:
            raise ToolError("INVALID_DAP", "无线调试队列深度无效，请检查工具板固件")
        super().set_packet_count(count)

    def set_packet_size(self, size):
        """AI:限制应用包大小。@param size 单包字节上限。@return 无，超出协议即拒绝。"""
        if type(size) is not int or not 64 <= size <= 512:
            raise ToolError("INVALID_DAP", "无线调试包长度无效，请检查工具板固件")
        super().set_packet_size(size)

    def _send(self, op: str):
        """AI:整批校验后才交给 pyOCD，不能重放未确认的写操作。@param op 打开、传送或关闭。@return 无。"""
        batch, self.pending = self.pending, []
        try:
            result = self.exchange({"op":op, "link":self.link, "step":self.step, "frames":[p.hex() for p in batch]})
            frames = result.get("frames")
            if (result.get("link") != self.link or type(result.get("step")) is not int or result["step"] != self.step
                    or not isinstance(frames, list) or len(frames) != len(batch)):
                raise ToolError("INVALID_DAP", "无线调试应答与当前请求不符，已停止传输")
            replies = []
            for request, raw in zip(batch, frames):
                if (not isinstance(raw, str) or not 4 <= len(raw) <= self.packet_size * 2 or len(raw) % 2
                        or not re.fullmatch("[0-9a-fA-F]+", raw) or int(raw[:2], 16) != request[0]):
                    raise ToolError("INVALID_DAP", "无线调试应答损坏或顺序错误，已停止传输")
                replies.append(bytes.fromhex(raw))
            self.replies.extend(replies)
            self.step += 1
        except Exception:
            # AI:执行情况不明，丢弃整批并封闭这次会话，板端按协议回收失联占用。
            self.failed = True
            self.replies.clear()
            raise

    def open(self):
        """AI:只允许建立一次独占会话。@return 无，无法独占时终止。"""
        if not self.closed or self.failed or self.step:
            raise ToolError("INVALID_DAP", "该无线调试会话已使用过")
        self._send("open")
        self.closed = False

    def write(self, data):
        """AI:暂存一个合法请求，绝不跨会话排队。@param data 单个 DAP 命令。@return 无。"""
        if (self.closed or self.failed or not 0 < len(data) <= self.packet_size
                or len(self.pending) + len(self.replies) >= self.packet_count):
            raise ToolError("INVALID_DAP", "无线调试通道不可写，已停止传输")
        self.pending.append(bytes(data))

    def read(self):
        """AI:按提交顺序返回一份应答，无待处理命令时拒绝。@return 当前帧。"""
        if self.closed or self.failed or not (self.pending or self.replies):
            raise ToolError("INVALID_DAP", "无线调试通道没有可用的应答")
        if not self.replies:
            self._send("transfer")
        return self.replies.popleft()

    def close(self):
        """AI:释放本次占用，不提交残留请求或尝试重连。@return 无。"""
        if self.closed:
            return
        self.closed = True
        self.pending.clear()
        self.replies.clear()
        if not self.failed:
            self._send("close")
