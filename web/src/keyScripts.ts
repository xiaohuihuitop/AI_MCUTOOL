export type KeyStep = { action: 'down' | 'up' | 'delay'; mask: number; ms: number }
export type KeyScript = { name: string; steps: KeyStep[]; repeat: number; infinite: boolean }
export const scriptLimit = 3
export const stepLimit = 128
export const keys = [1, 2, 3, 4, 5]
const minStepMs = 10 // AI:工具板能单独执行的最短按键状态。
const storageKey = 'mcutool.keyScripts'
const fileFormat = 'mcutool.keyScripts'
const fileLimit = 1024 * 1024 // AI:三份完整脚本仅几十 KB，限制误选大文件时的读取量。

/** AI:生成可直接修改的单次点按草稿。@returns 尚未保存的独立步骤。 */
export function newScript(): KeyScript {
  return {name:'', repeat:1, infinite:false, steps:[
    {action:'down', mask:1, ms:100},
    {action:'delay', mask:0, ms:100},
    {action:'up', mask:1, ms:100},
  ]}
}

/** AI:将增量按键动作转换为工具板的完整触点状态。@param script 编辑中的脚本。@returns 校验提示、板上步骤和各编辑步骤的起始毫秒数。 */
export function prepareScript(script: KeyScript) {
  const steps: {mask:number; duration_ms:number}[] = []
  const starts: number[] = []
  const states: number[] = []
  let mask = 0, duration = 0
  const result = (error: string) => ({error, steps, starts, states, duration})
  if (!Array.isArray(script.steps) || !script.steps.length || script.steps.length > stepLimit) return result('请设置 1～128 步。')
  for (const [i, step] of script.steps.entries()) {
    starts.push(duration)
    if (step.action === 'delay') {
      if (!Number.isInteger(step.ms) || step.ms < minStepMs || step.ms > 60000) return result(`第 ${i+1} 步的延迟须为 10～60000 毫秒的整数。`)
    } else {
      if (step.action !== 'down' && step.action !== 'up') return result(`第 ${i+1} 步的动作无效。`)
      if (!Number.isInteger(step.mask) || step.mask < 1 || step.mask > 31) return result(`请为第 ${i+1} 步选择按键。`)
      mask = step.action === 'down' ? mask | step.mask : mask & ~step.mask
    }
    states.push(mask)
    // AI:按键后紧跟延迟时直接用该延迟计时，不能再多加一次最短时长。
    if (step.action !== 'delay' && script.steps[i+1]?.action === 'delay') continue
    const ms = step.action === 'delay' ? step.ms : minStepMs
    steps.push({mask, duration_ms:ms})
    duration += ms
  }
  if (!script.name.trim()) return result('请填写脚本名称。')
  if (typeof script.infinite !== 'boolean' || (!script.infinite && (!Number.isInteger(script.repeat) || script.repeat < 1 || script.repeat > 1000))) {
    return result('执行次数须为 1～1000 的整数。')
  }
  if (duration * (script.infinite ? 1 : script.repeat) > 600000) return result(script.infinite ? '每轮不能超过 10 分钟。' : '总时长不能超过 10 分钟，请减少执行次数或缩短延迟。')
  return result('')
}

/** AI:从当前工作台读取并核对脚本，损坏的数据不用于操作硬件。@returns 已保存的脚本列表。 */
export function readScripts(): KeyScript[] {
  const data = localStorage.getItem(storageKey)
  if (data === null) return []
  const scripts = JSON.parse(data)
  if (!Array.isArray(scripts) || scripts.length > scriptLimit || scripts.some(script => prepareScript(script).error)) {
    throw new Error('按键脚本格式错误')
  }
  return scripts
}

/** AI:一次写入已校验的脚本列表。@param scripts 保存或删除后的列表。@returns 无，存储失败时抛错。 */
export function writeScripts(scripts: KeyScript[]) {
  localStorage.setItem(storageKey, JSON.stringify(scripts))
}

/** AI:导出脚本配置，排除本机运行状态与设备信息。@param scripts 用户勾选的脚本。@returns 可跨工作台使用的 JSON 文件内容。 */
export function encodeScripts(scripts: KeyScript[]) {
  const content = JSON.stringify({format:fileFormat, version:1, scripts}, null, 2)
  if (new Blob([content]).size > fileLimit) throw new Error('所选脚本超过 1 MB，请缩短名称后导出。')
  return content
}

/** AI:严格校验整份文件并构造独立的待选列表，未确认前不修改本机数据。@param file 用户选择的文件。@returns 所有可导入脚本，内容无效时抛错。 */
export async function decodeScripts(file: File): Promise<KeyScript[]> {
  if (file.size > fileLimit) throw new Error('文件超过 1 MB，请选择按键脚本文件。')
  let data
  try {
    data = JSON.parse(new TextDecoder('utf-8', {fatal:true}).decode(await file.arrayBuffer()))
  } catch { throw new Error('无法读取文件，请选择有效的 UTF-8 JSON 文件。') }
  if (data?.format !== fileFormat || data.version !== 1 || !Array.isArray(data.scripts)) {
    throw new Error('无法识别该文件，请选择 MCU TOOL 导出的按键脚本。')
  }
  if (!data.scripts.length || data.scripts.length > scriptLimit) throw new Error('一个文件应包含 1～3 个脚本。')
  return data.scripts.map((item: KeyScript, i: number) => {
    if (typeof item?.name !== 'string' || typeof item.infinite !== 'boolean' || !Array.isArray(item.steps)
        || (item.infinite && !Number.isInteger(item.repeat) && !Object.is(item.repeat, ''))
        || item.steps.length > stepLimit || item.steps.some(step => !step || typeof step !== 'object'
          || !Number.isInteger(step.mask) || step.mask < 0 || step.mask > 31
          || (!Number.isFinite(step.ms) && !Object.is(step.ms, '')))) {
      throw new Error(`第 ${i+1} 个脚本格式不正确。`)
    }
    const script = {name:item.name.trim(), infinite:item.infinite, repeat:item.repeat,
      steps:item.steps.map(({action,mask,ms}) => ({action,mask,ms}))}
    const {error} = prepareScript(script)
    if (error) throw new Error(`第 ${i+1} 个脚本，${error}`)
    return script
  })
}
