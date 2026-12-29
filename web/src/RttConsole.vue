<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ArrowDownToLine, Download, Eraser, Pause, Play, Terminal } from 'lucide-vue-next'
import { api, saveRtt, type TargetStatus } from './api'

const props = defineProps<{ task?:TargetStatus; visible:boolean; live:boolean; confirmed:boolean; runtime?:string }>()
const terminal = ref<HTMLElement>()
const mode = ref<'text'|'hex'>('text'), follow = ref(true), paused = ref(false)
const raw = ref(''), lost = ref(0), trimmed = ref(false), error = ref(''), saveError = ref(''), exporting = ref(false)
const key = computed(() => [props.runtime, props.task?.request_id].join('/'))
const listening = computed(() => props.task?.stage === 'listening')
const logLimit = 65536 // AI:仅保留本页最近 64 KiB 原始字节，后台各客户端仍有独立读取位置。
let after = 0, reading = false, generation = 0
type LogPage = {instance_id:string; next:number; lost:number; items:{request_id:string;data_hex:string}[]}

/** AI:按整字节限定显示量，跨批的中文在合并后解码。@returns 当前显示快照。 */
const display = computed(() => {
  const hex = raw.value
  if (mode.value === 'hex') return hex.replace(/(..)(?=.)/g,'$1 ').toUpperCase()
  const bytes = new Uint8Array(hex.length / 2)
  for (let i = 0; i < bytes.length; i++) bytes[i] = parseInt(hex.slice(i*2,i*2+2),16)
  return new TextDecoder().decode(bytes, {stream: listening.value})
})
/** AI:只清空当前页面，已发出的旧读取结果失效。@param cursor 下一次读取起点。@returns 无。 */
function clear(cursor:number) {
  generation++
  after = cursor
  raw.value = ''; lost.value = 0; trimmed.value = false; error.value = ''; saveError.value = ''
}
/** AI:使用状态帧中的新游标触发增量读取，隐藏、暂停或无新数据时不发请求。@returns 无。 */
async function read() {
  if (reading || error.value) return
  reading = true
  const current = generation
  try {
    while (props.live && props.visible && !paused.value && props.task?.rtt && after < (props.task.next ?? 0)) {
      const page = await api<LogPage>('/api/data/rtt?limit=64&after='+after)
      if (current !== generation || page.instance_id !== props.runtime || paused.value || !props.visible || !props.live) break
      if (page.next <= after) throw new Error('日志读取位置未更新，请核对后台状态')
      const text = page.items.filter(row => row.request_id === props.task?.request_id).map(row => row.data_hex).join('')
      lost.value += page.lost
      const combined = raw.value + text
      if (combined.length > logLimit * 2) trimmed.value = true
      raw.value = combined.slice(-logLimit * 2)
      after = page.next
    }
  } catch (e) {
    if (current === generation) error.value = (e as Error).message
  } finally {
    reading = false
    if (current !== generation) void read()
  }
}
/** AI:将当前视图交给本机保存，不改变独立采集的状态。@returns 无。 */
async function download() {
  exporting.value = true; saveError.value = ''
  try { await saveRtt(display.value) }
  catch (e) { saveError.value = (e as Error).message }
  finally { exporting.value = false }
}
watch(key, () => {
  paused.value = false; follow.value = true; clear(props.task?.after ?? 0)
}, {immediate:true})
watch([key, () => props.task?.next, () => props.visible, () => props.live, paused], read, {immediate:true})
watch([display, follow, () => props.visible], async () => {
  await nextTick()
  if (terminal.value && props.visible && follow.value) terminal.value.scrollTop = terminal.value.scrollHeight
})
</script>

<template>
  <section class="panel rtt-panel" aria-label="RTT 终端">
    <div class="panel-title">
      <h2><Terminal :size="18"/>RTT 终端</h2>
      <span class="rtt-count mono">{{ (task?.rtt ? task.received ?? 0 : 0).toLocaleString() }} B</span>
      <span class="badge" :class="{teal:listening && confirmed && !paused,amber:paused && confirmed}">
        {{ !confirmed && task?.active ? '状态未更新' : paused ? '显示已暂停' : listening ? '接收中' : task?.stage==='locating' ? '查找通道中' : '未接收' }}
      </span>
    </div>
    <slot/>
    <div class="rtt-log">
      <div class="log-tools">
        <button :aria-pressed="mode==='text'" @click="mode='text'">UTF-8</button>
        <button :aria-pressed="mode==='hex'" @click="mode='hex'">HEX</button>
        <span class="divider"/>
        <button :disabled="!task?.rtt" @click="paused=!paused"><component :is="paused?Play:Pause" :size="14"/>{{paused?'继续显示':'暂停显示'}}</button>
        <button :aria-pressed="follow" @click="follow=!follow"><ArrowDownToLine :size="14"/>跟随</button>
        <button class="push" :disabled="!raw || exporting" @click="download"><Download :size="14"/>导出日志</button>
        <button :disabled="!raw" @click="clear(Math.max(after, task?.next ?? 0))"><Eraser :size="14"/>清空日志</button>
      </div>
      <pre ref="terminal" aria-label="RTT 接收内容" tabindex="0" :class="{empty:!display}">{{display || (listening?(confirmed?'等待目标程序输出…':'状态未更新'):'启动接收后，在这里查看目标程序的 RTT 日志。')}}</pre>
    </div>
    <div class="rtt-foot">
      <span v-if="task?.rtt && task.address" class="mono">CH {{task.rtt.channel}} · 0x{{task.address.toString(16).toUpperCase().padStart(8,'0')}}</span>
      <span v-else>目标程序需初始化 SEGGER RTT 并写入上行通道。</span>
      <span v-if="paused && listening && confirmed">后台仍在接收</span>
      <span v-if="trimmed || lost" class="amber">{{lost ? '后台已覆盖 '+lost+' 个数据块。' : ''}}{{trimmed?'仅显示最近 64 KiB。':''}}</span>
    </div>
    <p v-if="saveError" class="inline-error" role="alert">{{saveError}}</p>
    <p v-if="error" class="inline-error" role="alert">{{error}} <button class="text-button" @click="error=''; read()">继续读取</button></p>
  </section>
</template>

<style scoped>
.rtt-panel{display:flex;flex-direction:column;min-width:0;min-height:396px}
.rtt-panel .panel-title{gap:10px;justify-content:flex-start;margin-bottom:14px}
.rtt-count{margin-left:auto;color:var(--muted);font-size:12px}
.rtt-log{min-height:233px;border-radius:7px;background:#101c2e;color:#e0ebfa;overflow:hidden;margin-top:14px;flex:1;display:flex;flex-direction:column}
.log-tools{display:flex;align-items:center;gap:4px;padding:7px 10px;flex-wrap:wrap;background:#1b2a40;border-bottom:1px solid #304058}
.log-tools button{display:inline-flex;align-items:center;gap:5px;border:0;background:transparent;color:#becce0;font-size:12px;border-radius:4px;padding:5px 7px}
.log-tools button[aria-pressed=true]{background:#2c4567;color:#e1eeff}
.log-tools button:hover:not(:disabled){background:#334b6e;color:white}
.log-tools .push{margin-left:auto}
.divider{height:14px;width:1px;background:#43516b;margin:0 5px}
pre{flex:1 1 0;height:0;min-height:0;overflow:auto;margin:0;padding:15px 16px;white-space:pre-wrap;word-break:break-all;font:13px/1.68 Consolas,'Microsoft YaHei',monospace;tab-size:4;scrollbar-color:#51647d transparent}
pre.empty{color:#94a7c1}
.rtt-foot{color:var(--muted);font-size:12px;margin-top:11px;display:flex;gap:12px;justify-content:space-between;flex-wrap:wrap}
@media(max-width:800px){.rtt-panel{min-height:max(465px,68dvh)}}
@media(max-width:640px){.log-tools{gap:3px;padding:7px}.log-tools button{padding:5px}.divider{display:none}.log-tools .push{margin-left:0}}
</style>
