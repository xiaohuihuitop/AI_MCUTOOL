"""AI:用真实 PyModbus 编解码和内存串口验证电源脚本，不访问硬件。"""

import json
import runpy
import struct
from pathlib import Path

import pytest
import serial
from pymodbus.framer.rtu import FramerRTU

SCRIPT = Path(__file__).resolve().parents[1] / 'integrations/skill/xhh-mcu-tool/scripts/rd_power.py'
main = runpy.run_path(str(SCRIPT))['main']
PORT = ['--port', 'test-port']
SET = ['set', '--voltage', '4.00', '--current', '0.20', '--enable']


class SerialPort:
    """AI:仅模拟电源端的串口收发和寄存器，保留客户端的完整 RTU 事务。"""

    def __init__(self):
        """@brief AI:创建初始关闭的虚拟电源。
        @return 无返回值。
        """
        self.regs = [60181, 0, 4567, 133, 0, 25, 0, 0, 400, 20] + [0] * 9
        self.frames = []
        self.buffer = b''
        self.closed = False
        self.fault = None

    @property
    def in_waiting(self):
        """@brief AI:报告当前可读字节数。
        @return 当前应答缓冲区长度。
        """
        return len(self.buffer)

    def read(self, size):
        """@brief AI:按请求长度读取应答。
        @param size 本次读取的最大字节数。
        @return 已取出的串口数据。
        """
        data, self.buffer = self.buffer[:size], self.buffer[size:]
        return data

    def write(self, frame):
        """@brief AI:检查请求并按功能码构造电源应答，支持注入一次故障。
        @param frame 串口发出的完整 RTU 请求。
        @return 已接收的字节数。
        """
        assert FramerRTU.check_CRC(frame[:-2], int.from_bytes(frame[-2:], 'big'))
        self.frames.append(frame)
        slave, fc, address, value = struct.unpack('>BBHH', frame[:6])
        if fc == 3:
            if self.fault == 'silent':
                return len(frame)
            data = self.regs[address:address + value]
            reply = bytes([slave, fc, value * 2]) + struct.pack(f'>{value}H', *data)
        elif fc == 16:
            assert address == 8 and value == 2 and frame[6] == 4
            self.regs[8:10] = struct.unpack('>HH', frame[7:11])
            reply = frame[:6]
        else:
            assert fc == 6 and address == 18 and value in (0, 1)
            self.regs[18] = value
            reply = frame[:6]
        if fc == 16 and self.fault:
            fault, self.fault = self.fault, None
            if fault == 'lost':
                return len(frame)
            if fault == 'exception':
                reply = bytes([slave, fc | 0x80, 2])
            if fault == 'echo':
                reply = struct.pack('>BBHH', slave, fc, address + 1, value)
        self.buffer = reply + FramerRTU.compute_CRC(reply).to_bytes(2, 'big')
        return len(frame)

    def close(self):
        """@brief AI:标记本次串口已释放。
        @return 无返回值。
        """
        self.closed = True


@pytest.fixture
def port(monkeypatch):
    """@brief AI:将底层串口限定到内存电源。
    @param monkeypatch pytest 提供的替换工具。
    @return 用于断言报文和输出状态的虚拟电源。
    """
    device = SerialPort()
    monkeypatch.setattr(serial, 'serial_for_url', lambda *args, **kwargs: device)
    return device


def write_args(tmp_path):
    """@brief AI:生成带设备身份和独立日志的写入参数。
    @param tmp_path 测试隔离目录。
    @return 命令行参数前缀。
    """
    return PORT + ['--serial', '4567', '--log', str(tmp_path / 'power.jsonl')]


def test_status_and_identity(port, capsys, tmp_path):
    """@brief AI:验证只读识别和串口复用后序列号不匹配时禁止写入。
    @param port 内存电源。
    @param capsys 标准输出捕获器。
    @param tmp_path 测试隔离目录。
    @return 无返回值。
    """
    assert main(PORT + ['status']) == 0
    identity, state = map(json.loads, capsys.readouterr().out.splitlines())
    assert identity['serial'] == 4567 and state['voltage_set'] == 4.0
    assert port.frames[0] == bytes.fromhex('01 03 00 00 00 06 C5 C8')
    assert port.closed
    port.regs[2] += 1
    assert main(write_args(tmp_path) + SET) == 1
    assert all(frame[1] == 3 for frame in port.frames)


def test_lost_write_reply(port, tmp_path):
    """@brief AI:写后无应答时只回读，保留事务及收发帧日志。
    @param port 内存电源。
    @param tmp_path 测试隔离目录。
    @return 无返回值。
    """
    port.regs[8:10] = [0, 0]
    port.fault = 'lost'
    assert main(write_args(tmp_path) + SET) == 0
    assert [f[1] for f in port.frames] == [3, 3, 16, 3, 6, 3]
    assert port.regs[8:10] == [400, 20] and port.regs[18] == 1
    events = [json.loads(line) for line in (tmp_path / 'power.jsonl').read_text('utf-8').splitlines()]
    assert any(e['event'] == 'write_result_unknown' for e in events)
    assert any(e['event'] == 'complete' and e['write_no_responses'] == 1 for e in events)
    traces = [e['entry'] for e in events if e['event'] == 'trace']
    assert [bytes.fromhex(t['hex']) for t in traces if t['direction'] == 'tx'] == port.frames
    assert all(t['crc_ok'] for t in traces)
    assert port.closed


@pytest.mark.parametrize('fault', ['exception', 'echo'])
def test_rejected_write_stops_output(port, tmp_path, fault):
    """@brief AI:错误应答不能当作成功，按原流程关断并回读。
    @param port 内存电源。
    @param tmp_path 测试隔离目录。
    @param fault 模拟协议异常或寄存器回显不符。
    @return 无返回值。
    """
    port.regs[18] = 1
    port.fault = fault
    assert main(write_args(tmp_path) + SET) == 1
    assert [f[1] for f in port.frames] == [3, 3, 16, 6, 3]
    assert port.frames[-2] == bytes.fromhex('01 06 00 12 00 00 29 CF')
    assert port.regs[18] == 0 and port.closed


@pytest.mark.parametrize(('step', 'current'), [([], 18), (['--current-step', '0'], 20)])
def test_ramp_and_shutdown(port, tmp_path, step, current):
    """@brief AI:核对自定义从站、阶梯终点和结束关断。
    @param port 内存电源。
    @param tmp_path 测试隔离目录。
    @param step 省略电流步长或显式保持限流。
    @param current 预期限流寄存器值，单位为 0.01 A。
    @return 无返回值。
    """
    args = write_args(tmp_path) + ['--slave', '7', 'ramp', '--voltage', '4', '--current', '0.20',
                                   '--steps', '2', '--voltage-step', '-0.05', '--interval', '0.9']
    assert main(args + step) == 0
    assert all(f[0] == 7 for f in port.frames)
    assert port.regs[8:10] == [390, current] and port.regs[18] == 0 and port.closed


def test_off_and_exclusive_log(port, tmp_path):
    """@brief AI:验证关断回读及已有日志不被覆盖。
    @param port 内存电源。
    @param tmp_path 测试隔离目录。
    @return 无返回值。
    """
    port.regs[18] = 1
    assert main(write_args(tmp_path) + ['off']) == 0
    assert port.closed and port.regs[18] == 0
    assert main(write_args(tmp_path) + SET) == 1
    assert [f[1] for f in port.frames] == [3, 6, 3]


def test_unconfirmed_identity_never_writes(port, tmp_path):
    """@brief AI:四次识别无应答后停止，禁止向身份未知的设备写入。
    @param port 内存电源。
    @param tmp_path 测试隔离目录。
    @return 无返回值。
    """
    port.fault = 'silent'
    assert main(write_args(tmp_path) + SET) == 1
    assert [frame[1] for frame in port.frames] == [3, 3, 3, 3]
    assert port.closed


def test_busy_port_is_not_reopened(monkeypatch, tmp_path):
    """@brief AI:端口被占用时直接退出，不重试或换用另一端口。
    @param monkeypatch pytest 提供的替换工具。
    @param tmp_path 测试隔离目录。
    @return 无返回值。
    """
    from unittest.mock import Mock
    opener = Mock(side_effect=serial.SerialException('busy'))
    monkeypatch.setattr(serial, 'serial_for_url', opener)
    assert main(write_args(tmp_path) + SET) == 1
    opener.assert_called_once()
    assert opener.call_args.args == ('test-port',)
