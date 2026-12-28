export type KeyStep = { action: 'down' | 'up' | 'delay'; mask: number; ms: number }
export type KeyScript = { name: string; steps: KeyStep[]; repeat: number; infinite: boolean }
export const scriptLimit = 3
export const stepLimit = 128
export const keys = [1, 2, 3, 4, 5]
const minStepMs = 10 // AI:工具板能单独执行的最短按键状态。
const storageKey = 'mcutool.keyScripts'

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
