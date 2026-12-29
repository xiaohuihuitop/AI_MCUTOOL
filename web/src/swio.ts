import type { Snapshot, TargetStatus } from './api'

export type SwioPort = {
  target:string; revision:number; voltage_mv:number; supply:boolean; ready:boolean; dap_active:boolean; can_enable:boolean
}

/** AI:区分电气控制与调试数据能力。@param state 当前快照。@returns 是否声明调试口开关。 */
export function supportsSwio(state:Snapshot|null) {
  return state?.device.hardware_revision === 'A3.4' && Array.isArray(state.device.capabilities) &&
    state.device.capabilities.includes('swd.configure')
}

/** AI:开关、状态图和任务提示只采信同一次启动的完整回读。@param state 当前快照。@param live 推送是否有效。@returns 可信调试口或未知。 */
export function currentPort(state:Snapshot|null, live:boolean):SwioPort|undefined {
  if (!live || !state?.connected || state.device_state_stale || !supportsSwio(state)) return
  const device = state.device, board = state.device_state, port = board?.swd
  if (!device.device_id || !device.boot_id || device.device_id !== board?.device_id || device.boot_id !== board?.boot_id ||
      !port || !Number.isInteger(port.revision) || port.revision < 0 || port.revision > 0xffffffff ||
      ![0,1800,3300,5000].includes(port.voltage_mv) || typeof port.target !== 'string' ||
      ['supply','ready','dap_active','can_enable'].some(key => typeof port[key] !== 'boolean')) return
  return port
}

/** AI:只展示当前板和本次启动的任务，断开后保留已收日志。@param state 后台快照。@returns 同一设备的调试任务。 */
export function currentTask(state:Snapshot|null):TargetStatus|undefined {
  const task = state?.target
  if (!state || !task?.request_id || task.device_id !== state.device.device_id || task.boot_id !== state.device.boot_id ||
      task.transport !== state.connection?.kind) return
  const port = state.device_state?.swd
  // AI:关闭后可查看刚接收的日志，重新启用另一次配置后不再挂着上一轮的结果。
  if (!task.active && port?.voltage_mv && port.revision !== task.swd_revision) return
  return task
}

/** AI:判断操作任务能否代表当前设备状态。@param state 快照。@param live 页面连接有效。@returns 活动状态是否可信。 */
export function liveTask(state:Snapshot|null, live:boolean) {
  const task = currentTask(state), port = currentPort(state,live)
  return Boolean(task?.active && port?.ready && task.swd_revision === port.revision && task.target === port.target &&
    task.voltage_mv === port.voltage_mv && task.supply === port.supply && task.transport === state?.connection?.kind)
}

/** AI:以明确单位显示请求的时钟上限。@param hz 频率。@returns 时钟文本。 */
export function clock(hz:number) { return hz < 1000000 ? (hz/1000)+' kHz' : (hz/1000000)+' MHz' }

/** AI:转换板端设置，不能当作电压读数。@param mv 毫伏。@returns 电平文本。 */
export function volts(mv:number) { return (mv / 1000)+' V' }

/** AI:按任务实际使用的通道显示来源，旧记录不推断连接方式。@param kind 设备通信类型。@returns 界面名称。 */
export function transportName(kind?:string) { return kind === 'http' ? 'Wi-Fi' : kind === 'usb' ? 'USB' : '' }

export const stageText:Record<string,string> = {
  connecting:'连接目标',halting:'复位并暂停',writing:'擦除与写入',verifying:'回读校验',starting:'复位运行',
  locating:'查找 RTT 控制块',listening:'正在接收 RTT',stopping:'正在停止接收',stopped:'接收已停止',
  done:'烧录完成',failed:'操作失败',unknown:'结果未知'
}
