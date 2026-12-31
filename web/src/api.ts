export type Sample = {channel: string; value: number | null; nominal: number | null; unit: string; quality: string; t_us: number; boot_id: string; device_id: string; cursor: number; seq?: number; stale?: boolean; age_ms?: number; break_before?: boolean}
export type Job = {request_id: string; method: string; state: string; action_id: number | null; actor: string; transport?: 'usb'|'http'; error: {message: string} | null; created_at: number; result: Record<string, unknown> | null}
export type ImageInfo = {target:string; filename:string; size:number; sha256:string; start:number; end:number; segments:number}
export type RttOptions = {channel:number; address:number|null}
export type TargetStatus = {
  active:boolean; stage:string; request_id?:string; device_id?:string; boot_id?:string; target?:string; hz?:number
  transport?:'usb'|'http'; swd_revision?:number; voltage_mv?:number; supply?:boolean; listening_at?:number; actor?:string
  after?:number; next?:number; percent?:number; received?:number; image?:ImageInfo; rtt?:RttOptions; address?:number
  flash?:{verified_bytes:number; core_state:string; elapsed_ms:number}; error?:{message:string}; failed_at?:string
}
export type Snapshot = {
  target?: TargetStatus;
  firmware_update?: {phase:string; target?:{device_id:string;boot_id:string;firmware_version:string};
    version?:string; cached_version?:string; new_boot_id?:string; received?:number; total?:number; message?:string};
  instance_id: string; connected: boolean; test_mode: boolean;
  device_time_us: number | null; measurement_lag_ms: number;
  connection?: {kind?:'usb'|'http';port?:string;address?:string};
  device: Record<string, any>; device_state: Record<string, any>; device_state_stale: boolean;
  control: {owner: {id: string; name: string; kind: string} | null; owner_active: boolean; revision: number; device_claimed: boolean};
  latest: Record<string, Sample>; jobs: Job[]; clients: {id: string; name: string; kind: string; active: boolean}[];
  recording: {state: string; path: string | null; error: string | null; written_records: number};
  last_error: {message: string} | null;
}

import { desktopCommand, isDesktop } from './desktop'

export const token = document.querySelector<HTMLMetaElement>('meta[name="mcutool-token"]')?.content ?? ''
let sessionId = ''

/** AI:设置当前页面会话。@param id 后台会话令牌。@returns 无。 */
export function setSession(id: string) { sessionId = id }
/** AI:取得当前页面会话。@returns 会话令牌，仅用于本机调用。 */
export function getSession() { return sessionId }
/** AI:访问同源后台，失败保留明确说明。@param path 接口路径。@param method HTTP方法。@param body 参数。@param keepalive 页面离开时是否继续发送。@returns JSON结果。 */
export async function api<T = any>(path: string, method = 'GET', body?: unknown, keepalive = false): Promise<T> {
  const file = body instanceof Blob
  const response = await fetch(path, {method, keepalive, headers: {'Authorization': `Bearer ${token}`, 'X-Session-ID': sessionId,
    'Content-Type': file ? 'application/octet-stream' : 'application/json'}, body: file ? body : body === undefined ? undefined : JSON.stringify(body)})
  const data = await response.json()
  if (!response.ok) {
    const message = data.error?.message ?? (Array.isArray(data.detail) ? data.detail.map((x: any) => x.msg).join('；') : '请求未完成，请检查输入和连接状态')
    throw new Error(message)
  }
  return data as T
}

/** AI:仅导出终端当前可见文本。@param content 快照，保留原有换行。@returns 已保存或取消。 */
export async function saveRtt(content: string): Promise<boolean> {
  const filename = `MCUTOOL-RTT-${new Date().toISOString().replace(/[:.]/g,'-')}.txt`
  if (isDesktop) return desktopCommand<boolean>('desktop_save_rtt', {filename, content})
  const url = URL.createObjectURL(new Blob([content], {type:'text/plain;charset=utf-8'}))
  const link = document.createElement('a'); link.href = url; link.download = filename; link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  return true
}
/** AI:下载原始记录文件。@param record 记录目录。@param filename 文件名。@returns 完成或抛错。 */
export async function download(record: string, filename: string) {
  if (isDesktop) {
    await desktopCommand('desktop_save_recording', {record, filename})
    return
  }
  const response = await fetch(`/api/recordings/${encodeURIComponent(record)}/${encodeURIComponent(filename)}`, {headers: {'Authorization': `Bearer ${token}`, 'X-Session-ID': sessionId}})
  if (!response.ok) throw new Error('记录文件下载失败')
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement('a'); link.href = url; link.download = filename; link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/** AI:导出脱敏诊断ZIP。@returns 是否已发起保存或下载，取消保存为false。 */
export async function exportDiagnostics(): Promise<boolean> {
  if (isDesktop) return desktopCommand<boolean>('desktop_export')
  const response = await fetch('/api/diagnostics', {headers: {'Authorization': `Bearer ${token}`, 'X-Session-ID': sessionId}})
  if (!response.ok) throw new Error('诊断日志导出失败，请检查后台连接')
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement('a'); link.href = url; link.download = 'MCUTOOL-诊断日志.zip'; link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  return true
}

/** AI:通过桌面保存框或浏览器下载按键脚本。@param content 脚本 JSON 文本。@returns 已保存或开始下载为 true，取消保存为 false。 */
export async function saveKeyScripts(content: string): Promise<boolean> {
  if (isDesktop) return desktopCommand<boolean>('desktop_save_key_scripts', {content})
  const url = URL.createObjectURL(new Blob([content], {type:'application/json;charset=utf-8'}))
  const link = document.createElement('a')
  link.href = url
  link.download = 'MCUTOOL-按键脚本.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  return true
}

/** AI:保存当前图表的CSV原始采样。@param filename 默认文件名。@param parts UTF-8无BOM文本块。@returns 已保存/开始下载为true，原生取消为false。 */
export async function saveWaveform(filename: string, parts: string[]): Promise<boolean> {
  // AI:仅在导出文件边界添加UTF-8标记，让表格软件直接打开时正确识别中文。
  const csvParts = ['\uFEFF', ...parts]
  if (isDesktop) return desktopCommand<boolean>('desktop_save_waveform', { filename, content: csvParts.join('') })
  const url = URL.createObjectURL(new Blob(csvParts, {type:'text/csv;charset=utf-8'}))
  const link = document.createElement('a'); link.href = url; link.download = filename; link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  return true
}
