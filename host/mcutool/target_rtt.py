"""AI:32 位小端 SEGGER RTT 上行读取，目标 RAM 仅写当前通道的读指针。"""
import struct

from .errors import ToolError
from .target_image import Profile, RAM_START


_SIGNATURE = b"SEGGER RTT\0"
_RECORD = 24  # AI:32 位控制块头和每个通道描述符各占 24 字节。


def validate_rtt(profile: Profile, channel: int, address: int | None) -> None:
    """AI:提交前检查通道与固定地址。@param profile 目标型号。@param channel 上行编号。@param address 控制块地址或自动搜索。@return 无。"""
    if type(channel) is not int or not 0 <= channel <= 7:
        raise ToolError("INVALID_RTT", "RTT 上行通道应为 0 至 7")
    if address is not None and (type(address) is not int or address % 4
                                or not profile.contains_ram(address, _RECORD * (2 + channel))):
        raise ToolError("INVALID_RTT", "控制块地址必须按 4 字节对齐并位于所选芯片 RAM 内")


class RttReader:
    """AI:单个采集者独占目标读指针。多个页面读取后台副本。"""

    def __init__(self, target, profile: Profile, channel: int, address: int | None):
        """AI:定位并核对控制块，不复位、不暂停、不消费日志。
        @param target 当前调试连接。@param profile 型号。@param channel 上行通道。@param address 固定地址或空。
        @return 无，歧义或未初始化时终止。
        """
        validate_rtt(profile, channel, address)
        self.target, self.profile, self.channel = target, profile, channel
        self.span = _RECORD * (channel + 2)
        if address is None:
            ram = self._bytes(RAM_START, min(profile.ram_kib * 1024, 65536))
            matches = []
            start = ram.find(_SIGNATURE)
            while start >= 0:
                if start % 4 == 0 and start + self.span <= len(ram):
                    matches.append(RAM_START + start)
                start = ram.find(_SIGNATURE, start + 1)
            if not matches:
                raise ToolError("RTT_NOT_FOUND", "未找到 RTT 控制块，请确认目标程序已初始化 SEGGER RTT")
            if len(matches) != 1:
                raise ToolError("RTT_AMBIGUOUS", "找到多个 RTT 标记，请指定控制块地址")
            address = matches[0]
        self.address = address
        self.identity, self.offset, _ = self._describe()
        self.buffer, self.size = self.identity[-2:]

    def _bytes(self, address: int, length: int) -> bytes:
        """AI:拒绝越界与短读。@param address RAM 地址。@param length 需要的字节数。@return 原始数据。"""
        if not self.profile.contains_ram(address, length):
            raise ToolError("INVALID_RTT", "RTT 数据超出目标 RAM")
        data = bytes(self.target.read_memory_block8(address, length))
        if len(data) != length:
            raise ToolError("RTT_READ", "RTT 数据读取不完整，已停止接收")
        return data

    def _describe(self):
        """AI:一次读取头和通道信息，防止采集中重启后继续引用旧缓冲。@return 标识、读偏移、写偏移。"""
        info = self._bytes(self.address, self.span)
        up, down = struct.unpack_from("<II", info, 16)
        total = (1 + up + down) * _RECORD
        if not info.startswith(_SIGNATURE) or not self.profile.contains_ram(self.address, total):
            raise ToolError("INVALID_RTT", "RTT 标记或通道数量无效，请核对程序和地址")
        if self.channel >= up:
            raise ToolError("INVALID_RTT", f"目标仅声明 {up} 个上行通道，请核对通道编号")
        buffer, size, write, read = struct.unpack_from("<4I", info, self.span - 20)
        if (size < 2 or not self.profile.contains_ram(buffer, size) or max(write, read) >= size
                or (buffer < self.address + total and buffer + size > self.address)):
            raise ToolError("INVALID_RTT", "上行通道未初始化或缓冲区无效，已停止接收")
        return (up, down, buffer, size), read, write

    def _available(self) -> int:
        """AI:识别控制块替换、指针突变及其他读取者。@return 本次快照可读字节数。"""
        identity, read, write = self._describe()
        if identity != self.identity or read != self.offset:
            raise ToolError("RTT_CHANGED", "RTT 通道已变化或另有程序读取，已停止接收")
        return (write - read) % self.size

    def read(self) -> bytes:
        """AI:读完一批并复核描述符后推进读指针，写回失败不重发。@return 最多 4096 字节，暂时无数据时为空。"""
        count = min(self._available(), 4096)
        if not count:
            return b""
        first = min(count, self.size - self.offset)
        data = self._bytes(self.buffer + self.offset, first)
        if first < count:
            data += self._bytes(self.buffer, count - first)
        if self._available() < count:
            raise ToolError("RTT_CHANGED", "目标写指针已变化，未更新读取位置")
        new_offset = (self.offset + count) % self.size
        # AI:RdOff 在所选上行描述符内偏移 16；不写通道数据、写指针或其他通道。
        self.target.write32(self.address + self.span - 8, new_offset)
        self.target.flush()
        self.offset = new_offset
        return data
