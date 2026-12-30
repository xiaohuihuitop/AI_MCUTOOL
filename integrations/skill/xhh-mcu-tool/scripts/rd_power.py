"""AI:通过本机串口直接控制 RD6018，写入后有界回读，不自动重发写入。"""

import argparse
import json
import sys
import time
from contextlib import closing, nullcontext
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

# AI:额外重读 3 次，共 4 次读取；写后及每次重读前均等待 0.3 秒。
READ_DELAY = 0.3
READ_ATTEMPTS = 4


class NoResponse(RuntimeError):
    """AI:底层事务已结束，但未收到设备应答。"""


class ConfirmationError(RuntimeError):
    """AI:有界回读后仍无法确认目标状态。"""


class Log:
    """AI:输出关键事件，逐条刷新完整事务日志。"""

    def __init__(self, stream=None):
        """@brief AI:创建事件记录器。
        @param stream UTF-8 文本流；None 时只输出关键事件。
        @return 无返回值。
        """
        self.stream = stream

    def emit(self, event, **data):
        """@brief AI:记录带时区的结构化事件。
        @param event 类型；data 事件字段。
        @return 无返回值。
        """
        row = dict(time=datetime.now().astimezone().isoformat(), event=event, **data)
        line = json.dumps(row, ensure_ascii=False)
        if self.stream is not None:
            self.stream.write(line + '\n')
            self.stream.flush()
        if event not in ('transaction', 'verification', 'trace', 'ramp_step'):
            print(line, flush=True)


def units(text, maximum=None):
    """@brief AI:将十进制电压或电流精确转换为百分之一整数。
    @param text 十进制参数；maximum 可选允许上限。
    @return 换算后的整数；非有限数、越界或精度不符时抛出 ValueError。
    """
    try:
        number = Decimal(str(text))
        if not number.is_finite():
            raise ValueError('参数必须为有限数')
        scaled = number * 100
        if scaled != scaled.to_integral_value():
            raise ValueError('参数必须是 0.01 的整数倍')
        if maximum is not None and not 0 <= number <= maximum:
            raise ValueError(f'参数必须位于 0～{maximum}')
        return int(scaled)
    except InvalidOperation as error:
        raise ValueError('参数不是有效十进制数') from error


def decode(regs):
    """@brief AI:解码 RD6018 地址 8～18 的状态。
    @param regs 长度为 11 的原始寄存器列表。
    @return 工作设定、测量值、保护及输出状态字典。
    """
    return dict(voltage_set=regs[0] / 100, current_limit=regs[1] / 100,
                voltage=regs[2] / 100, current=regs[3] / 100,
                power=((regs[4] << 16) | regs[5]) / 100,
                input_voltage=regs[6] / 100, keypad_lock=regs[7],
                protection=regs[8], mode=regs[9], output=regs[10])


class PowerSupply:
    """AI:串行控制器，传输层必须执行单次事务，不做隐藏重试。"""

    def __init__(self, transact, log, clock=time.monotonic, sleep=time.sleep):
        """@brief AI:注入串口事务和时钟。
        @param transact 单次 Modbus 事务函数；log 记录器。
        @param clock 单调时钟；sleep 等待函数。
        @return 无返回值。
        """
        self.transact, self.log = transact, log
        self.clock, self.sleep = clock, sleep
        self.read_retries = 0
        self.write_no_responses = 0

    def read(self, start, quantity, expected=None, delay_first=False, deadline=None):
        """@brief AI:读取并核对参数，首次读取加最多三次重读。
        @param start 首地址；quantity 数量；expected 相对索引到目标值的映射。
        @param delay_first 首次是否等待 0.3 秒；deadline 可选绝对截止时间。
        @return 核对后的寄存器列表；无法确认或超出时间预算时抛出异常。
        """
        for attempt in range(READ_ATTEMPTS):
            if delay_first or attempt:
                self.sleep(READ_DELAY)
            if deadline is not None and self.clock() >= deadline:
                raise ConfirmationError('回读超过本步截止时间，停止定时调节')
            if attempt:
                self.read_retries += 1
            try:
                regs = self.transact(dict(fc=3, start=start, quantity=quantity))
                if len(regs) != quantity:
                    raise ConfirmationError('寄存器数量不完整')
                matched = all(regs[index] == value for index, value in (expected or {}).items())
                self.log.emit('verification', start=start, attempt=attempt + 1,
                              expected=expected, values=regs, matched=matched)
                if matched:
                    if deadline is not None and self.clock() >= deadline:
                        raise ConfirmationError('回读完成时已超过本步截止时间')
                    return regs
                reason = '回读参数与目标不一致'
            except NoResponse as error:
                reason = str(error)
            self.log.emit('read_not_confirmed', start=start, attempt=attempt + 1,
                          reason=reason, retries_remaining=READ_ATTEMPTS - attempt - 1)
        raise ConfirmationError(f'地址 {start} 在 4 次回读后仍无法确认')

    def identify(self, serial=None):
        """@brief AI:只读识别型号和序列号。
        @param serial 可选预期序列号。
        @return 身份字典；型号或序列号不符时拒绝继续。
        """
        regs = self.read(0, 6)
        identity = dict(model=regs[0], serial=(regs[1] << 16) | regs[2],
                        firmware=regs[3] / 100, temperature=(-1 if regs[4] else 1) * regs[5])
        if regs[0] // 10 != 6018:
            raise ValueError(f'不支持此型号码，禁止套用 RD6018 量纲: {regs[0]}')
        if serial is not None and identity['serial'] != serial:
            raise ValueError(f'序列号不匹配: {identity["serial"]} != {serial}')
        self.log.emit('identified', **identity)
        return identity

    def change(self, fc, start, values, expected, deadline=None):
        """@brief AI:写一次并回读，写无应答仍核对结果，不自动重写。
        @param fc 功能码；start 地址；values 写值；expected 状态块相对索引和目标。
        @param deadline 可选本步截止时间。
        @return 已确认的地址 8～18 状态；失败时抛出异常。
        """
        try:
            self.transact(dict(fc=fc, start=start, values=values))
        except NoResponse as error:
            self.write_no_responses += 1
            self.log.emit('write_result_unknown', start=start, values=values, reason=str(error))
        return self.read(8, 11, expected, delay_first=True, deadline=deadline)

    def parameters(self, voltage, current, output, deadline=None):
        """@brief AI:同时设置电压和限流，核对原有输出及保护状态。
        @param voltage 百分之一伏；current 百分之一安；output 预期输出使能值。
        @param deadline 可选本步截止时间。
        @return 已确认的状态寄存器列表。
        """
        if not 0 <= voltage <= 6000 or not 0 <= current <= 1800:
            raise ValueError('电压或限流超出 RD6018 范围')
        return self.change(16, 8, [voltage, current],
                           {0: voltage, 1: current, 8: 0, 10: output}, deadline)

    def output(self, enabled, voltage=None, current=None):
        """@brief AI:控制输出，并通过回读确认通断和开启参数。
        @param enabled 是否开启；voltage/current 开启时已授权的设定原始值。
        @return 核对后的状态；关断不要求保护状态清零。
        """
        expected = {10: int(enabled)}
        if enabled:
            if voltage is None or current is None:
                raise ValueError('开启输出必须明确电压和限流')
            expected.update({0: voltage, 1: current, 8: 0})
        return self.change(6, 18, [int(enabled)], expected)


def execute(device, args, drain):
    """@brief AI:执行已校验命令，参数或开启操作失败时核对关断。
    @param device 电源控制器；args 参数；drain 已有通信帧保存函数。
    @return 无返回值；操作或关断失败均报告异常。
    """
    device.identify(args.serial)
    if args.command == 'off':
        try:
            state = device.output(False)
        except BaseException as error:
            device.log.emit('output_off_unconfirmed', reason=str(error),
                            action='请人工检查并关闭电源输出')
            raise
        device.log.emit('output_off', **decode(state))
        return
    state = device.read(8, 11)
    if args.command == 'status':
        device.log.emit('status', **decode(state))
        return
    if args.command == 'ramp' and state[10] != 0:
        raise ValueError('当前输出已开启；请先决定如何处理现有供电，再开始测试')
    if state[10] not in (0, 1):
        raise ValueError('输出状态无效，未改变设备')
    failed = True
    try:
        voltage, current = units(args.voltage, 60), units(args.current, 18)
        state = device.parameters(voltage, current, state[10])
        if args.command == 'set':
            if args.enable:
                state = device.output(True, voltage, current)
            drain()
            device.log.emit('parameters_confirmed', **decode(state))
        else:
            # AI:确认启动参数后再上电；按绝对期限调度，不追赶补发。
            device.output(True, voltage, current)
            started = device.clock()
            for step in range(1, args.steps + 1):
                due = started + step * args.interval
                device.sleep(max(0, due - device.clock()))
                if device.clock() - due > 0.5:
                    raise ConfirmationError('调度迟到超过 0.5 秒，停止测试')
                state = device.parameters(voltage + step * args.vstep,
                                          current + step * args.istep, 1,
                                          deadline=due + args.interval)
                device.log.emit('ramp_step', step=step, elapsed=device.clock() - started,
                                **decode(state))
                drain()
                if step % 30 == 0 or step == args.steps:
                    device.log.emit('progress', step=step, steps=args.steps, **decode(state))
        failed = False
    finally:
        if failed or args.command == 'ramp':
            try:
                state = device.output(False)
                device.log.emit('output_off', **decode(state))
            except BaseException as error:
                device.log.emit('output_off_unconfirmed', reason=str(error),
                                action='请人工检查并关闭电源输出')
                raise
            finally:
                drain()
    device.log.emit('complete', read_retries=device.read_retries,
                    write_no_responses=device.write_no_responses, **decode(state))


def parse_args(argv=None):
    """@brief AI:在连接串口前校验命令及完整阶梯序列。
    @param argv 可选命令行参数列表。
    @return 已校验参数；非法参数由 argparse 拒绝。
    """
    parser = argparse.ArgumentParser(description='RD6018 控制：写后等待 0.3 秒，回读最多重试 3 次')
    parser.add_argument('--port', required=True)
    parser.add_argument('--baud', type=int, default=115200)
    parser.add_argument('--slave', type=int, default=1)
    parser.add_argument('--serial', type=int, help='本次 status 核实的电源序列号，写操作必填')
    parser.add_argument('--log', type=Path, help='UTF-8 JSONL 日志，写操作必填且拒绝覆盖')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('status')
    commands.add_parser('off')
    for command in ('set', 'ramp'):
        sub = commands.add_parser(command)
        sub.add_argument('--voltage', required=True)
        sub.add_argument('--current', required=True)
        if command == 'set':
            sub.add_argument('--enable', action='store_true')
        else:
            sub.add_argument('--voltage-step', default='-0.01')
            sub.add_argument('--current-step', default='-0.01')
            sub.add_argument('--steps', type=int, required=True)
            sub.add_argument('--interval', type=float, default=1)
    args = parser.parse_args(argv)
    try:
        if not args.port.strip() or '://' in args.port:
            raise ValueError('请指定电源的本地串口')
        if not 1 <= args.slave <= 247 or args.baud <= 0:
            raise ValueError('非法从站地址或波特率')
        # AI:端口可能重新分配，写入前用本次核实的序列号匹配电源。
        if args.command != 'status' and args.serial is None:
            raise ValueError('写操作必须先用 status 核对电源，再传入 --serial')
        if args.command != 'status' and args.log is None:
            raise ValueError('写操作必须显式提供 --log')
        if args.command in ('set', 'ramp'):
            voltage, current = units(args.voltage, 60), units(args.current, 18)
        if args.command == 'ramp':
            args.vstep, args.istep = units(args.voltage_step), units(args.current_step)
            if args.steps <= 0 or not 0.3 < args.interval < float('inf'):
                raise ValueError('steps 必须为正数，interval 必须为大于 0.3 的有限秒数')
            if not 0 <= voltage + args.steps * args.vstep <= 6000:
                raise ValueError('阶梯终点电压超出范围')
            if not 0 <= current + args.steps * args.istep <= 1800:
                raise ValueError('阶梯终点限流超出范围')
    except ValueError as error:
        parser.error(str(error))
    return args


def exchange(client, slave, params):
    """@brief AI:发送一条 RD6018 寄存器请求，核对功能码及写入回显。
    @param client 已连接且禁用重发的 Modbus RTU 客户端。
    @param slave 本次电源的从站地址。
    @param params 功能码、寄存器起始地址及读取数量或写入值。
    @return 读取的寄存器或已核对回显的写入值。无有效应答时抛出 NoResponse。
    """
    from pymodbus.exceptions import ModbusIOException

    # AI:断线后禁止自动重连到可能已更换的电源。
    if not client.connected:
        raise ConnectionError('电源串口已断开')
    fc, start = params['fc'], params['start']
    try:
        if fc == 3:
            reply = client.read_holding_registers(start, count=params['quantity'], device_id=slave)
        elif fc == 6:
            reply = client.write_register(start, params['values'][0], device_id=slave)
        elif fc == 16:
            reply = client.write_registers(start, params['values'], device_id=slave)
        else:
            raise ValueError(f'不支持的 Modbus 功能码 {fc}')
    except ModbusIOException as error:
        # AI:仅无应答交给原有回读流程，协议异常或串口错误直接中止。
        if 'No response received after 0 retries' in str(error):
            raise NoResponse(str(error)) from error
        raise
    if reply.isError():
        raise ConfirmationError(f'电源拒绝功能码 {fc}，Modbus 异常码 {reply.exception_code}')
    if reply.dev_id != slave or reply.function_code != fc:
        raise ConfirmationError('电源应答的从站地址或功能码不符')
    if fc == 3:
        return reply.registers
    values = params['values']
    if reply.address != start or (fc == 6 and reply.registers != values) or (
            fc == 16 and reply.count != len(values)):
        raise ConfirmationError('电源写入回显与请求不符')
    return values


def run_serial(args, log):
    """@brief AI:独占本次电源串口，串行执行命令，结束后释放端口。
    @param args 已校验的串口参数、目标电源和控制命令。
    @param log 本次命令的事件与报文记录器。
    @return 无返回值。连接失败或操作未确认时向调用方报告异常。
    """
    from pymodbus.client import ModbusSerialClient
    from pymodbus.framer.rtu import FramerRTU

    session = uuid4().hex
    sequence = 0
    pending = []

    def trace_packet(sending, packet):
        """@brief AI:缓存实际收发帧，避免在串口收发中写文件。
        @param sending 发送时为真，接收时为假。
        @param packet 客户端收到或准备发送的 RTU 字节。
        @return 未修改的原始报文。
        """
        if log.stream is not None:
            # AI:分段接收时回调传入累计缓冲区，只保留同一帧的最新内容。
            if not sending and pending and pending[-1][0] == 'rx' and packet.startswith(pending[-1][2]):
                pending.pop()
            pending.append(('tx' if sending else 'rx', time.time(), bytes(packet)))
        return packet

    def drain():
        """@brief AI:将已收发的帧写入本次日志，不再访问设备。
        @return 无返回值。
        """
        nonlocal sequence
        for direction, stamp, packet in pending:
            sequence += 1
            valid = len(packet) >= 5 and FramerRTU.check_CRC(packet[:-2], int.from_bytes(packet[-2:], 'big'))
            log.emit('trace', entry=dict(event='frame', direction=direction, timestamp=stamp,
                     size=len(packet), hex=packet.hex(' ').upper(), complete=valid,
                     crc_ok=valid, seq=sequence, session=session))
        pending.clear()

    def transact(params):
        """@brief AI:执行并记录单次事务，重读及关断策略由电源控制器管理。
        @param params 本次寄存器请求。
        @return 读到的寄存器值或写入回显对应的值。
        """
        started = time.monotonic()
        try:
            result = exchange(client, args.slave, params)
        except Exception as error:
            log.emit('transaction', request=params, error=str(error), duration=time.monotonic() - started)
            raise
        log.emit('transaction', request=params, values=result, duration=time.monotonic() - started)
        return result

    # AI:禁止协议层重发，避免一次开关或调压命令在无应答时被执行多次。
    with closing(ModbusSerialClient(args.port, baudrate=args.baud, bytesize=8, parity='N',
                                    stopbits=1, timeout=0.3, retries=0, trace_packet=trace_packet)) as client:
        if not client.connect():
            raise ConnectionError(f'无法打开电源串口 {args.port}，请检查端口及占用')
        try:
            execute(PowerSupply(transact, log), args, drain)
        finally:
            drain()


def main(argv=None):
    """@brief AI:解析命令并在指定日志中记录独立电源控制结果。
    @param argv 可选命令行参数列表。
    @return 成功 0，失败 1，中断 130。
    """
    args = parse_args(argv)
    try:
        if args.log is not None:
            args.log = args.log.resolve()
            if Path(__file__).resolve().parents[1] in args.log.parents:
                raise ValueError('日志不能保存在技能目录')
            args.log.parent.mkdir(parents=True, exist_ok=True)
        context = args.log.open('x', encoding='utf-8') if args.log else nullcontext(None)
    except (OSError, ValueError) as error:
        print(f'无法创建日志: {error}', file=sys.stderr)
        return 1
    with context as stream:
        log = Log(stream)
        try:
            run_serial(args, log)
        except ImportError as error:
            log.emit('error', reason=f'请安装 pyserial 和 pymodbus 3.13.0，导入失败 {error}')
            return 1
        except KeyboardInterrupt:
            log.emit('interrupted')
            return 130
        except Exception as error:
            log.emit('error', reason=str(error))
            return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
