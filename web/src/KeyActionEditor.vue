<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { KeyRound, ListOrdered, Pencil, Play, Plus, Square } from 'lucide-vue-next'
import { saveKeyScripts, type Job } from './api'
import { decodeScripts, encodeScripts, keys, prepareScript, readScripts, scriptLimit, writeScripts, type KeyScript } from './keyScripts'
import KeyScriptDialog from './KeyScriptDialog.vue'

const props = defineProps<{
  canWrite: boolean
  busy: boolean
  visible: boolean
  jobs: Job[]
  boardMask?: number
  deviceTimeUs?: number | null
  command: (method: string, params: Record<string, unknown>, requestId?: string) => Promise<Job | undefined>
}>()

const scripts = ref<KeyScript[]>([])
const loadError = ref(false), saveError = ref('')
const editing = ref<number>()
const picker = ref<HTMLInputElement>(), transfer = ref<HTMLDialogElement>()
const importing = ref(false)
const choices = ref<KeyScript[]>([])
const selected = ref<number[]>([])
const transferError = ref(''), transferring = ref(false)
const freeSlots = computed(() => scriptLimit - scripts.value.length)
const tooMany = computed(() => importing.value && selected.value.length > freeSlots.value)
const held = ref<{key:number; source:string}>()
const local = ref<{id:string; script?:KeyScript}>()
const starting = ref(false), stopping = ref('')
const job = computed(() => props.jobs.find(j => ['keys.run','keys.loop'].includes(j.method) && ['accepted','running'].includes(j.state)))
const target = computed(() => local.value?.id ?? job.value?.request_id)
const running = computed(() => local.value?.script)
const available = computed(() => props.canWrite && !props.busy && !target.value && !stopping.value)
const canStop = computed(() => props.canWrite && !!target.value && !stopping.value)

try { scripts.value = readScripts() } catch { loadError.value = true }

/** AI:展示可勾选的脚本，确认前不写入脚本或文件。@param items 导入的脚本，导出时不传。@returns 弹窗已打开。 */
async function showTransfer(items?: KeyScript[]) {
  transferError.value = ''
  importing.value = !!items
  choices.value = items ?? scripts.value
  selected.value = choices.value.map((_, i) => i)
  await nextTick()
  transfer.value?.showModal()
}

/** AI:有空位时打开文件选择窗口。@returns 无。 */
function requestImport() {
  transferError.value = ''
  if (!freeSlots.value) { transferError.value = '已保存 3 个脚本，请先删除一个再导入。'; return }
  picker.value?.click()
}

/** AI:读取用户指定的单个文件，取消或校验失败时保留现有脚本。@returns 校验及预览完成。 */
async function pickScripts() {
  const file = picker.value?.files?.[0]
  if (!file) return
  picker.value!.value = ''
  transferring.value = true
  try { await showTransfer(await decodeScripts(file)) }
  catch (error) { transferError.value = (error as Error).message }
  finally { transferring.value = false }
}

/** AI:按原顺序导出或一次性追加选中的脚本，不执行硬件动作。@returns 保存完成或用户取消。 */
async function confirmTransfer() {
  if (transferring.value || !selected.value.length || tooMany.value) return
  transferError.value = ''
  transferring.value = true
  const chosen = choices.value.filter((_, i) => selected.value.includes(i))
  try {
    if (importing.value) {
      const next = [...scripts.value, ...chosen]
      writeScripts(next)
      scripts.value = next
    } else if (!await saveKeyScripts(encodeScripts(chosen))) return
    transfer.value?.close()
  } catch (error) {
    transferError.value = importing.value ? '无法保存脚本，请检查本机存储空间和权限。' : (error as Error).message
  } finally { transferring.value = false }
}

watch(() => props.jobs, (jobs, previous) => {
  const current = jobs.find(j => j.request_id === local.value?.id)
  // AI:较早启动的循环结束后会直接离开最近记录，尚未推送的新任务则继续等待。
  if (current ? !['accepted','running'].includes(current.state) : previous.some(j => j.request_id === local.value?.id)) {
    local.value = undefined
    held.value = undefined
  }
  const stopJob = jobs.find(j => j.request_id === stopping.value)
  if (stopJob && (!target.value || ['failed','unknown'].includes(stopJob.state))) stopping.value = ''
})

/** AI:手动按住与脚本共用五路触点，同一时刻只允许一个请求。@param script 已保存的脚本，手动时为空。@returns 后台受理完成。 */
async function start(script?: KeyScript) {
  const id = crypto.randomUUID()
  local.value = {id, script}
  starting.value = true
  // AI:同一触点连续保持十段，每段一分钟，正常松开由独立的停止请求决定。
  const steps = script ? prepareScript(script).steps : [{mask:1 << (held.value!.key - 1), duration_ms:60000}]
  const accepted = script?.infinite ? await props.command('keys.loop', {steps}, id)
    : await props.command('keys.run', {steps, repeat:script ? script.repeat : 10}, id)
  starting.value = false
  if (local.value?.id !== id) return
  if (!accepted) { local.value = undefined; held.value = undefined; return }
  // AI:本机回执前已松开时保留这次松开，绝不重新发送按下。
  if (!script && !held.value) await stop()
}

/** AI:只停止选定的按键任务，快速松开时由后台等待工具板编号。@returns 停止请求已提交。 */
async function stop() {
  if (!target.value || stopping.value || starting.value) return
  const id = crypto.randomUUID()
  stopping.value = id
  if (!await props.command('keys.stop', {request_id:target.value}, id)) stopping.value = ''
}

/** AI:记录按下来源，避免第二根手指松开第一个键。@param key 按键序号。@param source 对应的指针或键盘按键。@returns 无。 */
function press(key: number, source: string) {
  if (!available.value) return
  held.value = {key, source}
  void start()
}

/** AI:捕获指针，使移出按钮后的松开也能送达。@param event 按下事件。@param key 按键序号。@returns 无。 */
function pointerDown(event: PointerEvent, key: number) {
  if (event.button !== 0 || !available.value) return
  const button = event.currentTarget as HTMLElement
  button.setPointerCapture(event.pointerId)
  press(key, String(event.pointerId))
}

/** AI:松开当前手动按键，不影响脚本。@param source 来源标识，窗口失焦时无指定来源。@returns 无。 */
function release(source?: string) {
  if (!held.value || (source && held.value.source !== source)) return
  held.value = undefined
  void stop()
}

/** AI:窗口失焦或页面离开视为松开。@returns 无。 */
function releaseHeld() { release() }
/** AI:隐藏工作台时结束手动按住。@returns 无。 */
function visibilityChanged() { if (document.hidden) release() }
/** AI:即使焦点移出按钮，也能捕获键盘松开。@param event 抬键事件。@returns 无。 */
function keyUp(event: KeyboardEvent) { release(event.code) }

watch(() => props.visible, visible => { if (!visible) release() })
onMounted(() => {
  window.addEventListener('keyup', keyUp)
  window.addEventListener('blur', releaseHeld)
  window.addEventListener('pagehide', releaseHeld)
  document.addEventListener('visibilitychange', visibilityChanged)
})
onBeforeUnmount(() => {
  release()
  window.removeEventListener('keyup', keyUp)
  window.removeEventListener('blur', releaseHeld)
  window.removeEventListener('pagehide', releaseHeld)
  document.removeEventListener('visibilitychange', visibilityChanged)
})

/** AI:保存编辑结果或确认删除，写入失败时保留草稿。@param script 新脚本，删除时为空。@returns 无。 */
function save(script?: KeyScript) {
  const index = editing.value
  if (index === undefined || index >= scriptLimit || (running.value && scripts.value[index] === running.value)) return
  const next = scripts.value.slice()
  if (script) next[index] = script
  else next.splice(index, 1)
  try {
    writeScripts(next)
    scripts.value = next
    transferError.value = ''
    editing.value = undefined
  } catch { saveError.value = '无法保存脚本，请检查本机存储空间和权限。' }
}
</script>

<template>
  <section class="panel key-action-panel">
    <div class="panel-title">
      <h2><KeyRound :size="17"/>手动按键</h2>
      <span class="badge" :class="{teal:held}">{{ held ? 'K' + held.key + ' 按下' : running ? '脚本运行中' : stopping ? '松开中' : '按住接通' }}</span>
    </div>
    <div class="key-bank">
      <button v-for="key in keys" :key="key" type="button" class="key-cap"
        :class="{selected:held?.key===key, pressed:boardMask !== undefined && (boardMask & (1 << (key-1))) !== 0}"
        :aria-pressed="held?.key===key" :disabled="!available && held?.key!==key"
        @pointerdown="pointerDown($event,key)" @pointerup="release(String($event.pointerId))"
        @pointercancel="release(String($event.pointerId))" @lostpointercapture="release(String($event.pointerId))"
        @contextmenu.prevent @keydown.space.enter.prevent="!$event.repeat && press(key,$event.code)">
        <span class="pin-light"></span>K{{key}}
      </button>
    </div>
    <p class="hint">松开即断开，最长按住 10 分钟。断联时可能保持到超时。</p>
    <button v-if="target && !held && !running && !stopping && !starting" class="button stop" :disabled="!canStop" @click="stop">
      <Square :size="13"/>停止按键
    </button>

    <div class="panel-title scripts-title">
      <h2><ListOrdered :size="17"/>按键脚本 <span class="count">{{scripts.length}}/{{scriptLimit}}</span></h2>
      <div class="file-actions">
        <button class="text-button" aria-label="导入按键脚本" :disabled="loadError || transferring || !!held" @click="requestImport">导入</button>
        <button class="text-button" aria-label="导出按键脚本" :disabled="!scripts.length || transferring || !!held" @click="showTransfer()">导出</button>
      </div>
    </div>
    <input hidden ref="picker" type="file" accept=".json,application/json" aria-label="选择按键脚本文件" @change="pickScripts"/>
    <dialog v-if="choices.length" ref="transfer" aria-labelledby="transfer-title" @close="choices=[]; transferError=''" @cancel="transferring && $event.preventDefault()">
      <h2 id="transfer-title">{{importing ? '导入按键脚本' : '导出按键脚本'}}</h2>
      <p class="hint">{{importing ? '还可添加 ' + freeSlots + ' 个脚本。导入后不会自动执行。' : '将勾选的脚本保存到一个 JSON 文件中。'}}</p>
      <label v-for="(item,i) in choices" :key="i" class="file-choice">
        <input type="checkbox" v-model="selected" :value="i" :disabled="transferring"/>
        <span>{{item.name}}</span><small>{{item.steps.length}} 步 · {{item.infinite ? '持续循环' : item.repeat + ' 次'}}</small>
      </label>
      <p v-if="tooMany" class="inline-error" role="alert">可用位置不足，请减少勾选的脚本。</p>
      <p v-if="transferError" class="inline-error" role="alert">{{transferError}}</p>
      <div class="button-row">
        <button class="button" :disabled="transferring" @click="transfer?.close()">取消</button>
        <button class="button primary" :disabled="transferring || !selected.length || tooMany" @click="confirmTransfer">{{importing ? '确认导入' : '确认导出'}}</button>
      </div>
    </dialog>
    <p v-if="transferError && !transfer?.open" class="inline-error" role="alert">{{transferError}}</p>
    <p v-if="loadError" class="inline-error">无法读取本机按键脚本，请检查保存的数据。</p>
    <div v-for="(script,index) in scripts" :key="index" class="script">
      <button v-if="running===script" class="run stop" :disabled="!canStop || starting" @click="stop">
        <Square :size="14"/><span>{{stopping ? '正在停止…' : '停止 ' + script.name}}</span>
      </button>
      <button v-else class="run" :disabled="!available" :title="script.name" @click="start(script)">
        <Play :size="15"/><span>{{script.name}}</span><small>{{script.infinite ? '循环' : script.repeat + ' 次'}}</small>
      </button>
      <button class="icon-button" :aria-label="(running===script ? '查看过程 ' : '编辑 ') + script.name"
        :title="running===script ? '查看过程' : '查看与编辑'" @click="saveError=''; editing=index">
        <ListOrdered v-if="running===script" :size="17"/><Pencil v-else :size="15"/>
      </button>
    </div>
    <button v-if="!loadError && scripts.length < scriptLimit" class="button add" @click="saveError=''; transferError=''; editing=scripts.length">
      <Plus :size="15"/>新建脚本
    </button>
    <KeyScriptDialog v-if="editing!==undefined" :script="scripts[editing]" :save-error="saveError"
      :running="!!running && running===scripts[editing]" :job="job" :device-time-us="deviceTimeUs"
      :can-stop="canStop && !starting" @close="editing=undefined" @save="save" @stop="stop"/>
  </section>
</template>

<style scoped>
.key-action-panel{display:flex;flex-direction:column;gap:10px}
.panel-title{margin:0;gap:6px}
.panel-title h2{font-size:14px;gap:7px}
.key-bank{gap:6px}
.key-cap{min-width:0;padding:0;touch-action:none;user-select:none;font-weight:600;color:#405573;transition:none}
.key-cap:enabled:not(.selected):hover{border-color:#80a8ec;color:#1d55b9}
.key-cap.selected{color:white;background:var(--blue);border:1px solid #1c54c8;box-shadow:inset 0 3px 4px #163e9a66}
.key-cap.pressed{opacity:1}
.key-cap.pressed .pin-light{background:#16a57b}
.hint{font-size:11px;line-height:1.6}
.scripts-title{padding-top:15px;border-top:1px solid var(--line);margin-top:3px}
.file-actions{display:flex;gap:4px}
.file-actions button{padding:5px 3px}
dialog{width:min(402px,calc(100vw - 24px));border:1px solid var(--line);border-radius:12px;padding:20px;color:var(--ink);box-shadow:0 20px 70px #13274038}
dialog::backdrop{background:#16233866}
dialog .hint{margin:8px 0 16px;font-size:12px}
.file-choice{display:flex;align-items:center;gap:10px;padding:12px 10px;margin:7px 0;border:1px solid var(--line);border-radius:6px;cursor:pointer}
.file-choice:has(:checked){background:#f2f7ff;border-color:#9cbcf8}
.file-choice input{margin:0;min-height:16px;width:16px;accent-color:var(--blue);flex-shrink:0}
.file-choice span{font-size:13px;flex:1;overflow-wrap:anywhere;color:var(--ink)}
dialog .button-row{justify-content:flex-end;margin-top:20px}
.inline-error{margin:0}
.count,small{font-size:11px;color:var(--muted);font-weight:400;white-space:nowrap}
.script{display:flex;border:1px solid var(--line);border-radius:6px;align-items:center;overflow:hidden}
.run{flex:1;min-width:0;color:var(--ink);background:white;border:none;text-align:left;display:flex;gap:7px;padding:0 8px 0 10px;align-items:center;min-height:37px;font-size:13px}
.run span{white-space:nowrap;text-overflow:ellipsis;overflow:hidden;flex:1}
.run svg{color:var(--blue);flex-shrink:0}
.script .icon-button{border-left:1px solid var(--line);border-radius:0;height:37px}
.run:hover:enabled,.icon-button:hover,.add:hover{background:#eff5ff;color:var(--blue)}
.stop,.stop svg{background:#fff3f1;color:#b23c31}
.stop:hover:enabled{color:#9c3227;background:#ffe7e4}
.add{border:1px dashed #b7cae8;color:var(--blue);min-height:36px;background:#f9fbff}
</style>
