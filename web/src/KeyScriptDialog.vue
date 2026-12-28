<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { ArrowDown, ArrowUp, Plus, Square, Trash2, X } from 'lucide-vue-next'
import type { Job } from './api'
import { keys, newScript, prepareScript, stepLimit, type KeyScript, type KeyStep } from './keyScripts'

const props = defineProps<{
  script?: KeyScript
  running: boolean
  job?: Job
  deviceTimeUs?: number | null
  canStop: boolean
  saveError: string
}>()
const emit = defineEmits<{close:[]; save:[script?:KeyScript]; stop:[]}>()
const dialog = ref<HTMLDialogElement>(), list = ref<HTMLElement>()
const deleting = ref(false)
const draft = ref<KeyScript>(props.script ? {...props.script, steps:props.script.steps.map(step => ({...step}))} : newScript())
const plan = computed(() => prepareScript(draft.value))
const actions = {down:'按下', up:'弹起', delay:'延迟'}
/** AI:按接口顺序显示本步涉及的按键。@param mask 五路触点状态。@returns 按键名称列表。 */
function keyList(mask: number) {
  return keys.filter(key => mask & (1 << (key - 1))).map(key => 'K' + key).join('、')
}
const progress = computed(() => {
  const start = props.job?.result?.started_ms
  if (!props.running || typeof start !== 'number' || props.deviceTimeUs == null) return
  // AI:固件只报告开始时间，进度为估计值，不能据此判断实际触点状态或任务已完成。
  const elapsed = Math.max(0, props.deviceTimeUs / 1000 - start)
  const {duration, starts} = plan.value
  const cycle = Math.floor(elapsed / duration)
  if (!draft.value.infinite && cycle >= draft.value.repeat) return
  const chunk = Number(props.job?.result?.round ?? 1)
  const completed = (chunk - 1) * Math.min(1000, Math.floor(600000 / duration))
  const next = starts.findIndex(time => time > elapsed % duration)
  return {round:completed + cycle + 1, step:next === -1 ? starts.length : next}
})

/** AI:在末尾追加可编辑的动作，并将它滚入可见区域。@param action 新步骤类型。@returns 视图更新完成。 */
async function addStep(action: KeyStep['action']) {
  const steps = draft.value.steps
  if (steps.length >= stepLimit) return
  steps.push({action, mask:0, ms:100})
  await nextTick()
  list.value?.lastElementChild?.scrollIntoView({block:'nearest'})
}

/** AI:上下移动一整步，保留已选按键和延迟。@param index 原位置。@param offset 移动方向。@returns 无。 */
function move(index: number, offset: -1 | 1) {
  const steps = draft.value.steps
  const [step] = steps.splice(index, 1)
  steps.splice(index + offset, 0, step)
}

/** AI:将本次编辑交给按键面板持久化。@returns 无。 */
function save() {
  if (!props.running && !plan.value.error) emit('save', {...draft.value, name:draft.value.name.trim()})
}

onMounted(() => dialog.value?.showModal())
watch(() => progress.value?.step, () => list.value?.querySelector('.current')?.scrollIntoView({block:'nearest'}), {flush:'post'})
</script>

<template>
  <dialog ref="dialog" aria-labelledby="script-heading" @cancel.prevent="emit('close')">
    <header>
      <h2 id="script-heading">{{running ? '脚本执行过程' : script ? '编辑按键脚本' : '新建按键脚本'}}</h2>
      <button class="icon-button" aria-label="关闭弹窗" @click="emit('close')"><X :size="19"/></button>
    </header>
    <div v-if="running" class="overview">
      <strong>{{draft.name}}</strong>
      <span>{{draft.infinite ? '持续循环' : '执行 ' + draft.repeat + ' 次'}} · 每轮 {{plan.duration}} ms</span>
    </div>
    <div v-else class="settings">
      <label class="name">脚本名称<input v-model="draft.name" placeholder="例如，组合键开机" autofocus/></label>
      <label>执行次数<input v-model.number="draft.repeat" type="number" min="1" max="1000" :disabled="draft.infinite"/></label>
      <label class="loop"><input v-model="draft.infinite" type="checkbox"/>持续循环</label>
    </div>
    <div class="summary">
      <h3>执行步骤 <small>{{running ? '共 ' + draft.steps.length + ' 步' : draft.steps.length + ' / ' + stepLimit}}</small></h3>
      <span v-if="running" class="progress">{{progress ? '预计第 ' + progress.round + ' 轮 · 第 ' + progress.step + ' 步' : '执行中'}}</span>
      <span v-else-if="plan.duration">每轮 {{plan.duration}} ms</span>
    </div>
    <ol v-if="running" ref="list" aria-label="脚本执行步骤">
      <li v-for="(step,i) in draft.steps" :key="i" class="process" :class="{current:progress?.step===i+1}">
        <span class="number">{{i+1}}</span>
        <strong>{{actions[step.action]}} {{step.action==='delay' ? step.ms + ' 毫秒' : keyList(step.mask)}}</strong>
        <span>{{plan.states[i] ? keyList(plan.states[i]) + ' 保持按下' : '全部弹起'}}</span>
      </li>
    </ol>
    <ol v-else ref="list" aria-label="按键脚本步骤">
      <li v-for="(step,i) in draft.steps" :key="i">
        <span class="number">{{i+1}}</span>
        <select v-model="step.action" :aria-label="'第 ' + (i+1) + ' 步动作'">
          <option v-for="(label,action) in actions" :key="action" :value="action">{{label}}</option>
        </select>
        <div v-if="step.action==='delay'" class="delay">
          <input v-model.number="step.ms" type="number" min="10" max="60000" :aria-label="'第 ' + (i+1) + ' 步延迟'"/>毫秒
        </div>
        <div v-else class="choices">
          <button v-for="key in keys" :key="key" :aria-label="'第 ' + (i+1) + ' 步 K' + key"
            :aria-pressed="!!(step.mask & (1 << (key-1)))" @click="step.mask ^= 1 << (key-1)">K{{key}}</button>
        </div>
        <div class="tools">
          <button class="icon-button" :aria-label="'第 ' + (i+1) + ' 步上移'" :disabled="!i" @click="move(i,-1)"><ArrowUp :size="15"/></button>
          <button class="icon-button" :aria-label="'第 ' + (i+1) + ' 步下移'" :disabled="i===draft.steps.length-1" @click="move(i,1)"><ArrowDown :size="15"/></button>
          <button class="icon-button" :aria-label="'删除第 ' + (i+1) + ' 步'" :disabled="draft.steps.length===1" @click="draft.steps.splice(i,1)"><Trash2 :size="14"/></button>
        </div>
      </li>
    </ol>
    <div v-if="!running" class="add-row">
      <button v-for="(label,action) in actions" :key="action" class="button" :disabled="draft.steps.length>=stepLimit"
        :aria-label="'添加' + label" @click="addStep(action)"><Plus :size="14"/>{{label}}</button>
    </div>
    <p v-if="!running" class="hint">可多选按键。延迟时保持当前状态，未设置延迟的动作保持 10 毫秒。结束或停止时全部弹起。</p>
    <p v-if="saveError || (plan.error && draft.name)" class="inline-error" role="alert">{{saveError || plan.error}}</p>
    <footer v-if="running">
      <button class="button" @click="emit('close')">关闭</button>
      <button class="button stop" :disabled="!canStop" @click="emit('stop')"><Square :size="14"/>停止脚本</button>
    </footer>
    <footer v-else-if="deleting">
      <strong>删除这个脚本？</strong>
      <button class="button" @click="deleting=false">取消</button>
      <button class="button stop" @click="emit('save')">确认删除</button>
    </footer>
    <footer v-else>
      <button v-if="script" class="text-button delete" @click="deleting=true"><Trash2 :size="14"/>删除脚本</button>
      <button class="button" @click="emit('close')">取消</button>
      <button class="button primary" :disabled="!!plan.error" @click="save">保存脚本</button>
    </footer>
  </dialog>
</template>

<style scoped>
dialog{width:min(600px,calc(100vw - 24px));max-width:none;max-height:92dvh;padding:20px 22px 18px;border:1px solid var(--line);border-radius:12px;color:var(--ink);box-shadow:0 20px 70px #13274038}
dialog[open]{display:flex;flex-direction:column;gap:15px}
dialog::backdrop{background:#16233866}
header,.settings,.summary,.delay,.choices,.tools,.add-row,footer,.delete,.loop{display:flex;align-items:center;gap:8px}
header,.summary{justify-content:space-between}
h2{font-size:17px}
.settings{display:grid;grid-template-columns:minmax(0,1fr) 98px auto;align-items:end;gap:14px}
label{margin:0;min-width:0}
input,select{font-size:13px}
.loop{height:38px;color:var(--ink)}
.loop input{width:16px;min-height:16px;margin:0;accent-color:var(--blue)}
.summary{font-size:12px;color:var(--muted);margin-top:4px}
.summary h3{color:var(--ink)}
small{margin-left:5px;color:var(--muted);font-size:12px;font-weight:400}
.progress{color:var(--blue);font-weight:600}
ol{list-style:none;padding:0;margin:0;overflow:auto;min-height:54px;display:grid;gap:6px;scrollbar-gutter:stable}
li{display:grid;align-items:center;grid-template-columns:22px 82px minmax(0,1fr) auto;gap:12px;padding:9px;background:#f6f8fb;border:1px solid var(--line);border-radius:7px}
.overview{display:flex;justify-content:space-between;gap:8px;align-items:center;flex-wrap:wrap;overflow-wrap:anywhere}
.overview strong{font-size:16px}
.overview span,.process span:last-child{color:var(--muted);font-size:12px}
.process{grid-template-columns:22px 1fr auto;min-height:46px;font-size:13px}
.current{color:var(--blue);background:#eff5ff;border-color:#78a5f8}
.current .number{background:var(--blue);color:white;line-height:22px;border-radius:50%}
.number{text-align:center;font:13px Consolas,monospace;color:var(--muted)}
li select,li input{padding:6px 8px;margin:0;min-height:32px;background:white}
.delay{color:var(--muted);font-size:12px}
.delay input{width:100px}
.choices{gap:5px}
.choices button{font-size:12px;color:#475a70;border:1px solid #ced8e4;border-radius:5px;background:white;min-height:32px;flex:1;max-width:46px;padding:0}
.choices button[aria-pressed=true]{background:var(--blue);color:white;border-color:var(--blue)}
.choices button:hover:enabled{border-color:var(--blue)}
.tools{gap:1px}
.tools .icon-button{width:28px;height:31px}
.tools .icon-button:disabled{opacity:.35}
.icon-button:hover:enabled,.add-row button:hover:enabled{color:var(--blue);background:#e9effb}
.add-row button{font-size:12px;padding:6px 10px;min-height:32px;color:var(--blue)}
.inline-error,.hint{margin:0}
footer{border-top:1px solid var(--line);padding-top:15px;justify-content:flex-end;margin:0}
.delete,footer strong{margin-right:auto;color:#b33e34;padding-left:0;font-size:12px}
.stop{color:white;background:#b33e34;border-color:#b33e34}
@media(max-width:550px){
  dialog{padding:13px}
  dialog[open]{gap:11px}
  .settings{grid-template-columns:1fr auto;gap:8px}
  .name{grid-column:1/-1}
  li{grid-template-columns:18px 78px 1fr;gap:8px}
  .process{grid-template-columns:22px 1fr}
  .process span:last-child{grid-column:2}
  .choices,.delay{grid-column:1/-1;grid-row:2}
  .tools{justify-self:end}
  ol{min-height:96px;scrollbar-gutter:auto}
  .add-row{gap:5px}
  .add-row button{padding:6px;flex:1}
  footer .button{padding:6px 9px}
}
</style>
