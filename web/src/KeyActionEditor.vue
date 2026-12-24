<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowDown, ArrowUp, KeyRound, Play, Plus, Square, Trash2 } from 'lucide-vue-next'
import type { Job } from './api'

type KeyStep = { mask: number; duration_ms: number }

const props = defineProps<{
  canWrite: boolean
  busy: boolean
  job?: Job
  boardMask: number
  command: (method: string, params: Record<string, unknown>) => Promise<void>
  cancel: () => Promise<void>
}>()

const templateId = ref('single')
const selectedMask = ref(1)
const holdMask = ref(3)
const clickMask = ref(4)
const pressMs = ref(100)
const gapMs = ref(100)
const holdMs = ref(1000)
const repeat = ref(1)
const infinite = ref(false)
const steps = ref<KeyStep[]>([])
const keyNames = [1, 2, 3, 4, 5]

const totalMs = computed(() => steps.value.reduce((total, step) => total + Number(step.duration_ms || 0), 0))
const validSteps = computed(() => steps.value.length > 0
  && steps.value.length <= 128
  && steps.value.every(step => Number.isInteger(step.mask) && step.mask >= 0 && step.mask <= 31
    && Number.isInteger(step.duration_ms) && step.duration_ms >= 10 && step.duration_ms <= 60000)
  && totalMs.value <= 600000)
const canRun = computed(() => props.canWrite && !props.busy && validSteps.value
  && (infinite.value || (Number.isInteger(repeat.value) && repeat.value >= 1 && repeat.value <= 1000)))

function cloneSteps(value: KeyStep[]) {
  return value.map(step => ({...step}))
}

function applyTemplate() {
  const press = Math.max(10, Math.min(60000, Number(pressMs.value) || 100))
  const release = Math.max(10, Math.min(60000, Number(gapMs.value) || 100))
  const hold = Math.max(10, Math.min(60000, Number(holdMs.value) || 1000))
  const down = selectedMask.value || 1
  if (templateId.value === 'double') {
    steps.value = cloneSteps([
      {mask: down, duration_ms: press},
      {mask: 0, duration_ms: release},
      {mask: down, duration_ms: press},
      {mask: 0, duration_ms: release},
    ])
  } else if (templateId.value === 'hold-double') {
    const held = holdMask.value || 1
    const click = clickMask.value || 4
    steps.value = cloneSteps([
      {mask: held, duration_ms: hold},
      {mask: held | click, duration_ms: press},
      {mask: held, duration_ms: release},
      {mask: held | click, duration_ms: press},
      {mask: held, duration_ms: release},
      {mask: 0, duration_ms: release},
    ])
  } else if (templateId.value === 'long') {
    steps.value = cloneSteps([{mask: down, duration_ms: hold}, {mask: 0, duration_ms: release}])
  } else if (templateId.value === 'single') {
    steps.value = cloneSteps([{mask: down, duration_ms: press}, {mask: 0, duration_ms: release}])
  }
}

function toggleMask(target: {mask: number}, key: number) {
  target.mask ^= 1 << (key - 1)
}

function addStep() {
  if (steps.value.length < 128) steps.value.push({mask: 0, duration_ms: 100})
}

function removeStep(index: number) {
  if (steps.value.length > 1) steps.value.splice(index, 1)
}

function moveStep(index: number, direction: -1 | 1) {
  const target = index + direction
  if (target < 0 || target >= steps.value.length) return
  const current = steps.value[index]
  steps.value[index] = steps.value[target]
  steps.value[target] = current
}

async function submit() {
  if (!canRun.value) return
  if (infinite.value) await props.command('keys.loop', {steps: cloneSteps(steps.value)})
  else await props.command('keys.run', {steps: cloneSteps(steps.value), repeat: repeat.value})
}

watch(templateId, applyTemplate, {immediate: true})
</script>

<template>
  <section class="panel key-action-panel">
    <div class="panel-title">
      <h2><KeyRound :size="18"/>按键模拟</h2>
      <span class="badge" :class="{teal:job}">{{ job ? (job.method === 'keys.loop' ? '持续执行' : '执行中') : '空闲' }}</span>
    </div>

    <label>按键动作模板
      <select v-model="templateId" aria-label="按键动作模板">
        <option value="single">单击</option>
        <option value="double">双击</option>
        <option value="long">长按</option>
        <option value="hold-double">按住组合期间双击</option>
        <option value="custom">自定义步骤</option>
      </select>
    </label>

    <div class="key-action-options">
      <div class="key-action-field">
        <span>模板按键</span>
        <div class="key-action-keys">
          <button v-for="key in keyNames" :key="'template-' + key" type="button" class="key-action-key key-cap" :class="{selected:(selectedMask & (1 << (key - 1))) !== 0,pressed:(boardMask & (1 << (key - 1))) !== 0}" :aria-pressed="(selectedMask & (1 << (key - 1))) !== 0" @click="selectedMask ^= 1 << (key - 1); applyTemplate()">K{{key}}</button>
        </div>
      </div>
      <label>按下 / ms<input v-model.number="pressMs" type="number" min="10" max="60000" aria-label="按下 / ms" @change="applyTemplate"/></label>
      <label>释放 / ms<input v-model.number="gapMs" type="number" min="10" max="60000" aria-label="释放 / ms" @change="applyTemplate"/></label>
      <label v-if="templateId === 'long' || templateId === 'hold-double'">保持 / ms<input v-model.number="holdMs" type="number" min="10" max="60000" aria-label="保持 / ms" @change="applyTemplate"/></label>
    </div>

    <div v-if="templateId === 'hold-double'" class="key-action-options">
      <div class="key-action-field">
        <span>保持按键</span>
        <div class="key-action-keys">
          <button v-for="key in keyNames" :key="'hold-' + key" type="button" class="key-action-key key-cap" :class="{selected:(holdMask & (1 << (key - 1))) !== 0,pressed:(boardMask & (1 << (key - 1))) !== 0}" :aria-pressed="(holdMask & (1 << (key - 1))) !== 0" @click="holdMask ^= 1 << (key - 1); applyTemplate()">K{{key}}</button>
        </div>
      </div>
      <div class="key-action-field">
        <span>插入双击按键</span>
        <div class="key-action-keys">
          <button v-for="key in keyNames" :key="'click-' + key" type="button" class="key-action-key key-cap" :class="{selected:(clickMask & (1 << (key - 1))) !== 0,pressed:(boardMask & (1 << (key - 1))) !== 0}" :aria-pressed="(clickMask & (1 << (key - 1))) !== 0" @click="clickMask ^= 1 << (key - 1); applyTemplate()">K{{key}}</button>
        </div>
      </div>
    </div>

    <div class="key-action-summary">
      <span>步骤 {{steps.length}} / 128</span>
      <span>本轮 {{totalMs}} ms / 600000 ms</span>
      <button type="button" class="text-button" :disabled="templateId !== 'custom'" @click="addStep"><Plus :size="14"/>添加步骤</button>
    </div>
    <div class="key-action-steps" aria-label="按键动作步骤">
      <div v-for="(step,index) in steps" :key="index" class="key-action-step">
        <span class="key-action-index">{{index + 1}}</span>
        <div class="key-action-keys">
          <button v-for="key in keyNames" :key="key" type="button" class="key-action-key key-cap" :class="{selected:(step.mask & (1 << (key - 1))) !== 0,pressed:(boardMask & (1 << (key - 1))) !== 0}" :aria-label="'第 ' + (index + 1) + ' 步 K' + key" :aria-pressed="(step.mask & (1 << (key - 1))) !== 0" @click="toggleMask(step,key)">K{{key}}</button>
        </div>
        <label class="key-action-duration">持续 / ms<input v-model.number="step.duration_ms" type="number" min="10" max="60000" :aria-label="'第 ' + (index + 1) + ' 步持续时间'"/></label>
        <div class="key-action-reorder">
          <button type="button" class="icon-button bordered" :disabled="index===0" :aria-label="'第 ' + (index + 1) + ' 步上移'" @click="moveStep(index,-1)"><ArrowUp :size="14"/></button>
          <button type="button" class="icon-button bordered" :disabled="index===steps.length-1" :aria-label="'第 ' + (index + 1) + ' 步下移'" @click="moveStep(index,1)"><ArrowDown :size="14"/></button>
          <button type="button" class="icon-button bordered" :disabled="steps.length===1" :aria-label="'删除第 ' + (index + 1) + ' 步'" @click="removeStep(index)"><Trash2 :size="14"/></button>
        </div>
      </div>
    </div>
    <p v-if="!validSteps" class="inline-error">每步必须是 10～60000 ms，总时长不能超过 600000 ms。</p>

    <div class="key-action-run">
      <label class="key-action-repeat"><span>执行次数</span><input v-model.number="repeat" type="number" min="1" max="1000" aria-label="执行次数" :disabled="infinite"/></label>
      <label class="key-action-infinite"><input v-model="infinite" type="checkbox" aria-label="持续循环"/>持续循环，直到取消</label>
    </div>
    <div class="button-row">
      <button class="button primary grow" :disabled="!canRun" @click="submit"><Play :size="15"/>{{infinite ? '开始循环' : '执行按键'}}</button>
      <button class="button" :disabled="!job" @click="cancel"><Square :size="14"/>取消</button>
    </div>
    <p class="hint">动作在工具板上按步骤计时。持续循环会按固件的 600000 ms 单轮限制自动接续，取消当前板上动作时同时结束循环。</p>
  </section>
</template>
