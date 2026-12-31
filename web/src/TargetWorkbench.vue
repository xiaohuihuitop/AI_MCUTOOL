<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { AlertTriangle, Check, CheckCircle2, Cpu, FileCode2, HardDriveDownload, LoaderCircle, Play, PlugZap, RefreshCw, Square, UploadCloud, X } from 'lucide-vue-next'
import RttConsole from './RttConsole.vue'
import { clock, currentPort, currentTask, liveTask, stageText, supportsSwio, transportName, volts } from './swio'
import { api, type ImageInfo, type Job, type Snapshot } from './api'

type Profile = {name:string; flash_kib:number; ram_kib:number; pack:string; installed:boolean; levels_mv:number[]}
type Catalog = {profiles:Profile[]; max_size:number; clocks_hz:number[]}
type Action = 'enable'|'disable'|'flash'|'rtt'
const props = defineProps<{ state:Snapshot|null; live:boolean; canWrite:boolean; visible:boolean }>()
const catalog = ref<Catalog>(), fileInput = ref<HTMLInputElement>(), dialog = ref<HTMLDialogElement>()
const checking = ref(false), environment = ref('')
const target = ref(''), draftTarget = ref(''), hz = ref(1000000), voltage = ref(0), supply = ref(false)
const image = ref<ImageInfo>(), reading = ref(false), dragging = ref(false), afterFlash = ref(false)
const channel = ref(0), manual = ref(false), address = ref(''), checked = ref(false)
const modal = ref<Action|null>(null), sending = ref(false), pending = ref(''), error = ref(''), fileError = ref('')
let upload = 0, confirmationKey = ''
const profile = computed(() => catalog.value?.profiles.find(row => row.name === target.value))
const device = computed(() => props.state?.device)
const board = computed(() => props.state?.device_state)
const swd = computed(() => currentPort(props.state, props.live))
const supported = computed(() => supportsSwio(props.state))
const armed = computed(() => Boolean(swd.value?.voltage_mv || swd.value?.supply))
const link = computed(() => props.state?.connection?.kind)
const wireless = computed(() => link.value === 'http')
const transport = computed(() => transportName(link.value))
const dataSupported = computed(() => supported.value && device.value?.capabilities.includes(wireless.value ? 'swd.dap' : 'cmsis-dap.v2'))
const task = computed(() => currentTask(props.state))
const taskLive = computed(() => liveTask(props.state, props.live))
const active = computed(() => Boolean(task.value?.active))
// AI:同名程序重新编译后内容可能改变，只有摘要和目标都一致时才展示绿色校验结果。
const sameImage = computed(() => !!image.value && image.value.target === task.value?.target &&
  image.value.sha256 === task.value?.image?.sha256)
const busy = computed(() => sending.value || !!pending.value || reading.value || checking.value)
const portLocked = computed(() => active.value || busy.value || swd.value?.dap_active)
const voltageOptions = [1800,3300,5000]
const draftProfile = computed(() => catalog.value?.profiles.find(row => row.name === draftTarget.value))
const levels = computed(() => voltageOptions.filter(value => draftProfile.value?.levels_mv.includes(value) &&
  Array.isArray(device.value?.swd?.levels_mv) && device.value.swd.levels_mv.includes(value)))
const clocks = computed(() => catalog.value?.clocks_hz.filter(value => !supported.value ||
  (Array.isArray(device.value?.swd?.clocks_hz) && device.value.swd.clocks_hz.includes(value))) ?? [])
const powerConflict = computed(() => supply.value && (board.value?.power !== 'off' || board.value?.charge !== false))
const access = computed(() => {
  if (!props.state?.connected) return '支持 USB 或 Wi-Fi 连接，可离线检查程序。'
  if (!supported.value) return '当前工具板未提供 SWIO，可离线检查程序。'
  if (!swd.value) return '状态未更新，请核对连接。'
  if (!props.canWrite) return '取得操作权后可控制调试口。'
  if (!active.value && swd.value.dap_active) return '调试口正由其他程序使用。'
  if (wireless.value && props.state.jobs.some(j=>j.method.startsWith('network.') && ['accepted','running'].includes(j.state))) return '请等待 Wi-Fi 连接稳定。'
  if (board.value?.power_switching || board.value?.output_sequence_id || board.value?.charge_cycle_id) return '请先结束供电时序。'
  return ''
})
const portLabel = computed(() => {
  if (!props.state?.connected) return '未连接'
  if (!supported.value) return '不支持'
  if (!swd.value) return '状态未更新'
  if (swd.value.dap_active && !active.value) return '已占用'
  if (armed.value) return swd.value.ready ? '已开启' : '未就绪'
  return swd.value.can_enable ? '已关闭' : '放电中'
})
const portInfo = computed(() => {
  if (!swd.value || !armed.value) return access.value || (swd.value?.can_enable ? '开启时选择供电方式和调试电平。' : '请等待调试口放电完成。')
  return [transport.value, volts(swd.value.voltage_mv), swd.value.supply ? '调试口供电' : '目标自供电'].join(' · ')
})
const canOpen = computed(() => !access.value && !portLocked.value && !!catalog.value && !armed.value && swd.value?.can_enable && !swd.value.ready)
const canEnable = computed(() => canOpen.value && !!draftProfile.value && levels.value.includes(voltage.value) &&
  !powerConflict.value && (!supply.value || device.value?.swd?.vcc_supported === true))
const canDisable = computed(() => !access.value && armed.value && !portLocked.value)
const ready = computed(() => !access.value && dataSupported.value && !portLocked.value && armed.value && swd.value?.ready &&
  swd.value.target === target.value && profile.value?.installed && clocks.value.includes(hz.value))
const addressValue = computed(() => manual.value ? Number(address.value) : null)
const validRtt = computed(() => !manual.value || (/^0x[0-9a-f]{8}$/i.test(address.value) && addressValue.value! % 4 === 0 &&
  addressValue.value! >= 0x20000000 && addressValue.value! + 24 * (2 + channel.value) <= 0x20000000 + (profile.value?.ram_kib ?? 0) * 1024))
const canFlash = computed(() => ready.value && image.value?.target === target.value && (!afterFlash.value || validRtt.value))
// AI:确认的依据包括实际回读的供电、目标和操作权。即使板端漏更新修订号，也要撤销旧弹窗。
const contextKey = computed(() => JSON.stringify([props.state?.instance_id, props.state?.connected, link.value,
  device.value?.device_id, device.value?.boot_id, props.state?.control.revision, props.canWrite, swd.value?.revision,
  swd.value?.voltage_mv, swd.value?.supply, swd.value?.target, swd.value?.ready, swd.value?.can_enable, swd.value?.dap_active]))
const stage = computed(() => task.value?.stage ?? 'idle')
const title = computed(() => modal.value === 'flash' ? '确认在线烧录' : modal.value === 'disable' ? '关闭 SWIO 调试口' : '开启 SWIO 调试口')
const confirmVoltage = computed(() => modal.value === 'enable' && (voltage.value === 1800 || voltage.value === 5000))

/** AI:显示固定宽度的 32 位地址。@param n 地址。@returns 十六进制文本。 */
function hex(n:number) { return '0x'+n.toString(16).toUpperCase().padStart(8,'0') }
/** AI:获取可选芯片及匹配的本机算法。@returns 无。 */
async function loadProfiles() {
  error.value = ''
  try { catalog.value = await api<Catalog>('/api/target/profiles') }
  catch (e) { error.value = (e as Error).message }
}
/** AI:检查选定型号的本机烧录环境，不触碰工具板。@returns 无。 */
async function checkEnvironment() {
  const selected = target.value
  checking.value = true; error.value = ''; environment.value = ''
  try {
    const result = await api<{algorithm:string;pyocd:string}>('/api/target/check?target='+encodeURIComponent(selected))
    if (selected === target.value) environment.value = '已加载 '+result.algorithm.split('/').pop()+' · pyOCD '+result.pyocd
  } catch (e) { error.value = (e as Error).message }
  finally { checking.value = false }
}
/** AI:切换选择时使尚未返回的文件检查失效。@returns 无。 */
function removeImage() {
  upload++; reading.value = false; image.value = undefined; fileError.value = ''
  if (fileInput.value) fileInput.value.value = ''
}
/** AI:只提交用户拖入或选择的单个文件，完成后才可烧录。@param files 选定内容。@returns 无。 */
async function choose(files:FileList|null) {
  dragging.value = false
  if (!files?.length || active.value || busy.value) return
  const file = files[0], count = files.length
  removeImage()
  if (!profile.value) { fileError.value = '请先选择目标型号。'; return }
  if (count !== 1) { fileError.value = '每次请选择一个程序文件。'; return }
  if (file.size > catalog.value!.max_size) { fileError.value = '文件超过 8 MiB，请选择需要下载的程序。'; return }
  const id = upload
  reading.value = true
  try {
    const query = new URLSearchParams({target:target.value,filename:file.name})
    const summary = await api<ImageInfo>('/api/target/image?'+query, 'POST', file)
    if (id === upload) image.value = summary
  } catch (e) { if (id === upload) fileError.value = (e as Error).message }
  finally { if (id === upload) reading.value = false }
}
/** AI:确认框锁定此次观察到的身份和调试口修订号。@param action 待确认动作。@returns 无。 */
function confirm(action:Action) {
  if (action === 'enable') {
    draftTarget.value = target.value
    voltage.value = 0; supply.value = false
  }
  confirmationKey = contextKey.value
  checked.value = false; modal.value = action
  dialog.value?.showModal()
}
/** AI:关闭确认框，不产生设备请求。@returns 无。 */
function dismiss() { dialog.value?.close(); modal.value = null }
/** AI:一次提交后按原请求号等待推送结果，响应中断不自动重发。@param action 操作类型。@returns 无。 */
async function submit(action:Action) {
  const port = swd.value
  if (!port || busy.value || !props.canWrite || (action !== 'rtt' && confirmationKey !== contextKey.value)) return
  if (action === 'flash' && !canFlash.value || action === 'rtt' && (!ready.value || !validRtt.value) ||
    action === 'enable' && (!canEnable.value || (confirmVoltage.value && !checked.value)) ||
    action === 'disable' && !canDisable.value) return
  dismiss()
  const base = {device_id:device.value!.device_id,boot_id:device.value!.boot_id,swd_revision:port.revision}
  const enable = action === 'enable', setup = enable || action === 'disable'
  const method = setup ? 'swd.configure' : action === 'flash' ? 'target.flash' : 'target.rtt'
  const params = setup ? {...base,target:enable ? draftTarget.value : '', voltage_mv:enable ? voltage.value : 0,
    supply:enable && supply.value,wiring_confirmed:enable,confirm_5v:enable && voltage.value === 5000}
    : {...base,target:target.value,hz:hz.value,
        rtt:action === 'rtt' || afterFlash.value ? {channel:channel.value,address:addressValue.value} : null,
        ...(action==='flash' ? {sha256:image.value!.sha256,confirm_flash:true} : {})}
  const id = crypto.randomUUID()
  sending.value = true; error.value = ''
  try {
    const job = await api<Job>('/api/commands','POST',{request_id:id,method,params})
    pending.value = job.request_id
  } catch (e) { error.value = (e as Error).message+'（请求 '+id.slice(0,12)+'）' }
  finally { sending.value = false }
}
/** AI:只停止当前可见会话的接收。@returns 无。 */
async function stop() {
  sending.value = true; error.value = ''
  try { await api('/api/target/stop','POST',{request_id:task.value?.request_id}) }
  catch (e) { error.value = (e as Error).message }
  finally { sending.value = false }
}
watch([pending,()=>props.state?.jobs], () => {
  if (!pending.value) return
  const job = props.state?.jobs.find(row => row.request_id === pending.value)
  if (!job || ['accepted','running'].includes(job.state)) return
  if (job.error && job.request_id !== task.value?.request_id) error.value = job.error.message
  pending.value = ''
})
watch(target, () => { removeImage(); environment.value = '' })
watch(draftTarget, () => { voltage.value = 0 })
watch([voltage, supply], () => { checked.value = false })
watch(contextKey, () => {
  if (modal.value) dismiss()
  if (armed.value && swd.value) target.value = swd.value.target
}, {immediate:true})
watch(() => props.state?.instance_id, () => { pending.value = ''; removeImage() })
watch(() => props.live, value => { if (!value && modal.value) dismiss() })
watch([() => device.value?.device_id, () => device.value?.boot_id, link], (_, [previousDevice]) => {
  if (!previousDevice) return
  channel.value = 0; manual.value = false; address.value = ''; afterFlash.value = false
})
watch(() => task.value?.request_id, () => {
  if (task.value?.active && task.value.rtt) {
    channel.value = task.value.rtt.channel
    manual.value = task.value.rtt.address !== null
    address.value = manual.value ? hex(task.value.rtt.address!) : ''
  }
}, {immediate:true})
onMounted(loadProfiles)
</script>

<template>
  <div class="target-workbench">
    <div class="target-column">
      <section class="panel target-config" aria-label="SWIO 调试口设置">
        <div class="panel-title">
          <h2><PlugZap :size="19"/>SWIO 调试口</h2>
          <span class="port-label" :class="{enabled:armed && swd?.ready}">{{portLabel}}</span>
          <button class="switch" role="switch" aria-label="SWIO 调试口" :aria-checked="armed" :class="{on:armed}"
            :title="active ? stage==='listening'?'停止接收后可关闭调试口':'请等待调试操作结束' : access || (armed?'关闭 SWIO 调试口':'开启 SWIO 调试口')"
            :disabled="armed ? !canDisable : !canOpen" @click="confirm(armed?'disable':'enable')"><span></span></button>
        </div>
        <p class="port-info" :class="{selected:armed}">{{portInfo}}</p>
        <p v-if="armed && access" class="hint amber">{{access}}</p>
        <p v-if="supported && state?.connected && !dataSupported" class="hint amber">{{wireless?'当前工具板未开放无线烧录和 RTT。':'当前工具板未开放 USB 烧录和 RTT。'}}</p>
      </section>
      <div v-if="error" class="alert error target-message" role="alert">
        <AlertTriangle :size="16"/><span>{{error}}</span>
        <button class="icon-button push-right" aria-label="关闭调试提示" @click="error=''"><X :size="16"/></button>
      </div>
      <section class="panel programmer" aria-label="在线烧录">
        <div class="panel-title">
          <h2><Cpu :size="18"/>在线烧录</h2>
          <span v-if="task?.image && active && !task.flash" class="badge">{{taskLive ? stageText[stage] : '状态未更新'}}</span>
          <span v-else-if="image" class="file-ok"><CheckCircle2 :size="14"/>文件检查通过</span>
        </div>
        <div class="target-fields">
          <label>目标型号
            <select v-model="target" :disabled="armed || portLocked" aria-label="目标型号">
              <option value="">请选择芯片型号</option>
              <option v-for="p in catalog?.profiles" :key="p.name" :value="p.name">{{p.name}}</option>
            </select>
          </label>
          <label>SWD 时钟上限
            <select v-model="hz" :disabled="portLocked || !clocks.length" aria-label="SWD 时钟上限">
              <option v-if="!clocks.includes(hz)" :value="hz" disabled>{{clocks.length?'请选择':'未开放'}}</option>
              <option v-for="n in clocks" :key="n" :value="n">{{clock(n)}}</option>
            </select>
          </label>
        </div>
        <div v-if="profile" class="chip-size">
          <span>Flash {{profile.flash_kib}} KiB · RAM {{profile.ram_kib}} KiB</span>
          <button v-if="profile.installed" class="text-button" :disabled="busy || active" @click="checkEnvironment">{{checking?'检查中…':'检查环境'}}</button>
        </div>
        <p class="file-ok" v-if="environment"><CheckCircle2 :size="14"/>{{environment}}</p>
        <p class="pack-needed" v-if="profile && !profile.installed">请安装 Keil 芯片包 {{profile.pack}}。<button class="text-button" @click="loadProfiles">重新检查</button></p>
        <button v-if="!catalog && error" class="text-button" @click="loadProfiles"><RefreshCw :size="14"/>重新加载型号</button>
        <div class="file-caption">程序文件</div>
        <input ref="fileInput" type="file" accept=".hex,.bin,.elf,.axf" hidden @change="choose(($event.target as HTMLInputElement).files)"/>
        <div class="dropzone" :class="{dragging,loaded:image}" @dragover.prevent="dragging=true" @dragleave="dragging=false" @drop.prevent="choose($event.dataTransfer?.files ?? null)">
          <template v-if="image">
            <div class="file-name">
              <FileCode2 :size="19"/><strong :title="image.filename">{{image.filename}}</strong>
              <button class="text-button" :disabled="active || busy" @click="fileInput?.click()">重新选择</button>
              <button class="icon-button" :disabled="active || busy" aria-label="移除文件" @click="removeImage"><X :size="15"/></button>
            </div>
            <div class="file-data">{{image.size.toLocaleString()}} B · {{image.segments}} 段</div>
            <span class="mono">{{hex(image.start)}} – {{hex(image.end)}}</span>
            <span class="mono digest" :title="image.sha256">SHA-256 {{image.sha256.slice(0,16)}}…</span>
          </template>
          <template v-else>
            <component :is="reading?LoaderCircle:UploadCloud" :size="24" :class="{spinning:reading}"/>
            <div>{{reading?'正在检查文件…':profile?'拖入程序文件，或':'先选择目标型号，再'}} <button class="text-button" :disabled="!profile || active || busy" @click="fileInput?.click()">选择文件</button></div>
            <span>BIN、HEX、ELF、AXF · 最大 8 MiB</span>
          </template>
        </div>
        <p v-if="fileError" class="inline-error" role="alert">{{fileError}}</p>
        <div class="flash-actions">
          <label class="check-label"><input v-model="afterFlash" type="checkbox" :disabled="active || busy"/>烧录后接收 RTT</label>
          <button class="button primary full" :disabled="!canFlash" @click="confirm('flash')"><HardDriveDownload :size="16"/>开始烧录</button>
        </div>
        <p v-if="!sameImage || !task?.flash" class="write-mode">按扇区写入 · 回读校验 · 复位运行</p>
        <div v-if="taskLive && task?.image && !task.flash" class="progress" role="status">
          <span>{{stageText[stage]}}</span><progress v-if="stage==='writing'||stage==='verifying'" max="100" :value="task?.percent"></progress>
          <span v-if="stage==='writing'||stage==='verifying'">{{task?.percent}}%</span>
        </div>
        <div v-if="task?.flash && sameImage" class="flash-proof">
          <Check :size="15"/><span>最近烧录 · {{task.image?.filename}} · {{task.flash.verified_bytes.toLocaleString()}} 字节回读校验通过，复位后内核{{task.flash.core_state==='sleeping'?'处于休眠':'已运行'}} · {{(task.flash.elapsed_ms/1000).toFixed(2)}} s</span>
        </div>
        <p v-else-if="task?.flash && image && target===task.target" class="hint amber file-changed">当前文件与上次烧录内容不同。上次结果见操作记录。</p>
        <p v-else-if="task?.flash && !image && !reading && target===task.target" class="hint file-changed">最近烧录 · {{task.image?.filename}} · SHA-256 {{task.image?.sha256.slice(0,16)}}… · 已通过回读，详情见操作记录。</p>
        <p v-if="task?.error" class="inline-error" role="alert">
          {{stage==='unknown'?'烧录结果未知，请先核对设备，勿重复烧录':task.failed_at==='locating'?'RTT 未启动':task.failed_at==='listening'?'RTT 接收中断':stageText[task.failed_at ?? ''] || '调试'}} · {{task.error.message}}
        </p>
      </section>
    </div>
    <RttConsole :task="task" :runtime="state?.instance_id" :live="live" :confirmed="taskLive" :visible="visible">
      <div class="rtt-set">
        <select v-model="channel" :disabled="active || busy" aria-label="上行通道">
          <option v-for="i in 8" :key="i" :value="i-1">CH {{i-1}}</option>
        </select>
        <select v-model="manual" :disabled="active || busy" aria-label="控制块定位">
          <option :value="false">自动搜索 RAM</option><option :value="true">指定控制块地址</option>
        </select>
        <input v-if="manual" v-model.trim="address" class="mono" aria-label="RTT 控制块地址" :disabled="active || busy" placeholder="0x20000000" maxlength="10"/>
        <button v-if="stage==='listening'||stage==='stopping'" class="button compact-button" :disabled="!canWrite || busy || stage==='stopping'" @click="stop"><Square :size="14"/>停止接收</button>
        <button v-else class="button compact-button" :disabled="!ready || !validRtt" @click="submit('rtt')"><Play :size="14"/>开始接收</button>
      </div>
      <p v-if="manual && !validRtt" class="hint amber">请输入所选芯片 RAM 内按 4 字节对齐的地址。</p>
    </RttConsole>

    <dialog ref="dialog" class="target-dialog" aria-labelledby="target-dialog-title" @cancel="modal=null">
      <div class="dialog-head">
        <h2 id="target-dialog-title">{{title}}</h2>
        <button class="icon-button" aria-label="关闭确认窗口" @click="dismiss"><X :size="18"/></button>
      </div>
      <p class="dialog-board">{{transport}} · {{device?.device_id}}</p>
      <template v-if="modal==='enable'">
        <label>目标型号
          <select v-model="draftTarget" aria-label="启用时的目标型号">
            <option value="">请选择芯片型号</option>
            <option v-for="p in catalog?.profiles" :key="p.name" :value="p.name">{{p.name}}</option>
          </select>
        </label>
        <p v-if="image && draftTarget!==image.target" class="hint amber">更换型号后需要重新选择程序文件。</p>
        <div class="field-caption">供电方式</div>
        <div class="source segmented">
          <button :class="{selected:!supply}" :aria-pressed="!supply" @click="supply=false">目标自供电</button>
          <button :disabled="device?.swd?.vcc_supported!==true" :class="{selected:supply}" :aria-pressed="supply" @click="supply=true">调试口供电</button>
        </div>
        <div class="field-caption">调试电平<span>按目标实际电压选择</span></div>
        <div class="voltage-row">
          <button v-for="n in voltageOptions" :key="n" :class="{selected:n===voltage}" :aria-pressed="n===voltage"
            :disabled="!levels.includes(n)" @click="voltage=n">{{volts(n)}}</button>
        </div>
        <p v-if="powerConflict" class="warning-text">请先关闭主供电和充电通路，再使用调试口供电。</p>
        <p v-else-if="supply" class="warning-text">请断开目标板的其他电源。负载预算 100 mA，调试口没有 100 mA 限流保护。</p>
        <p v-else class="warning-text">目标自供电时，调试口 VCC 悬空。请核对目标端的实际电压。</p>
        <label v-if="confirmVoltage" class="check-label"><input type="checkbox" v-model="checked"/>{{voltage===5000?'已核对目标板供电及调试引脚均允许 5 V':'已按完整料号确认支持 1.8 V，并核对目标端实际电压'}}</label>
      </template>
      <template v-else-if="swd">
        <dl>
          <dt>目标芯片</dt><dd>{{swd.target}}</dd>
          <dt>SWIO 调试口</dt><dd>{{volts(swd.voltage_mv)}} · {{swd.supply?'调试口供电':'目标自供电'}}</dd>
          <template v-if="modal==='flash' && image">
            <dt>程序文件</dt><dd>{{image.filename}}</dd>
            <dt>写入范围</dt><dd class="mono">{{hex(image.start)}} – {{hex(image.end)}} · {{image.size.toLocaleString()}} B</dd>
            <dt>SHA-256</dt><dd class="mono">{{image.sha256}}</dd>
            <dt>时钟上限</dt><dd>{{clock(hz)}}</dd>
            <dt v-if="afterFlash">烧录后</dt><dd v-if="afterFlash">接收 RTT · CH {{channel}} · {{manual?address:'自动搜索 RAM'}}</dd>
          </template>
        </dl>
        <p class="warning-text" v-if="modal==='flash'">将覆盖被测设备的程序。请核对芯片完整料号、容量和文件，烧录期间保持供电和{{wireless?' Wi-Fi ':' USB '}}连接。</p>
        <p class="warning-text" v-else-if="modal==='disable'">{{swd.supply?'关闭后将切断调试口供电，目标板会断电。':'关闭后调试信号停止驱动，目标板保持自供电。'}}</p>
      </template>
      <div class="button-row">
        <button class="button" @click="dismiss">取消</button>
        <button class="button primary" :disabled="!canWrite || busy || (confirmVoltage && !checked) || (modal==='flash' && !canFlash) || (modal==='enable' && !canEnable) || (modal==='disable' && !canDisable)" @click="modal && submit(modal)">
          {{modal==='flash'?'确认烧录':modal==='disable'?'确认关闭':'确认启用'}}
        </button>
      </div>
    </dialog>
  </div>
</template>

<style scoped>
.target-workbench{display:grid;grid-template-columns:clamp(336px,32%,414px) minmax(0,1fr);gap:16px;flex:1;min-width:0;align-items:stretch}
.target-column{display:flex;flex-direction:column;gap:14px;min-width:0}
.target-config .panel-title{margin:0;justify-content:flex-start;gap:10px}
.port-label{margin-left:auto;color:var(--muted);font-size:12px}
.port-label.enabled,.port-info.selected{color:#04795f}
.target-config .switch{flex:none}
.target-config p{margin:9px 0 0;font-size:12px;line-height:1.55;overflow-wrap:anywhere}
.port-info{color:var(--muted)}
.target-message{overflow-wrap:anywhere;margin:0}
.panel-title h2 svg,.dropzone>svg,.file-name>svg{color:var(--blue)}
.programmer{display:flex;flex-direction:column;min-width:0}
.target-fields{display:grid;grid-template-columns:minmax(0,1.37fr) minmax(110px,1fr);gap:12px}
.target-fields label,.target-dialog label{margin:0;min-width:0}
.target-fields select,.target-dialog select{width:100%;margin-top:7px;height:36px}
.target-fields select:disabled,.rtt-set select:disabled{opacity:1;color:#405369}
.chip-size,.field-caption{display:flex;justify-content:space-between;align-items:center;gap:5px}
.chip-size{font-size:12px;color:var(--muted);margin-top:8px;flex-wrap:wrap}
.chip-size button,.pack-needed button,.file-name button{font-size:12px;min-height:23px;padding:2px 0}
.pack-needed{font-size:12px;line-height:1.6;color:var(--amber);margin:9px 0 0;overflow-wrap:anywhere}
.file-caption,.field-caption{margin:16px 0 7px;font-size:13px;font-weight:500;color:#405570}
.field-caption span{font-size:12px;color:var(--muted);font-weight:400}
.source button{flex:1}
.voltage-row{display:flex;gap:8px}
.voltage-row button{flex:1;border:1px solid #d7e1ea;background:white;font-size:13px;color:var(--ink);padding:9px 4px;border-radius:5px}
.voltage-row button.selected{border-color:var(--blue);color:#184fbe;background:#eef4ff;font-weight:600}
.dropzone{min-width:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;min-height:116px;border:1px dashed #aebfd3;background:#f7faff;padding:12px 14px;border-radius:7px;font-size:13px}
.dropzone.loaded{align-items:stretch;border-style:solid;border-color:#dce4ef}
.dropzone.dragging{border-color:var(--blue);background:#edf4ff}
.dropzone.dragging>*{pointer-events:none}
.dropzone>span,.file-data{font-size:12px;color:var(--muted);overflow-wrap:anywhere}
.file-name{display:flex;min-width:0;align-items:center;gap:7px}
.file-name strong{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:14px}
.file-name>:not(strong){flex:none}
.file-name .icon-button{height:22px;width:22px}
.file-ok,.flash-proof{display:flex;gap:6px;font-size:12px;align-items:center;color:#087968;overflow-wrap:anywhere}
.file-ok svg,.flash-proof svg{flex:none}
p.file-ok{margin:7px 0 0}
.flash-actions{margin-top:15px;display:grid;gap:14px}
.flash-actions .button{min-height:38px}
.write-mode{text-align:center;font-size:12px;color:var(--muted);margin:9px 0 0}
.flash-proof{line-height:1.65}
.check-label{display:flex;align-items:center;gap:7px;margin:0;cursor:pointer;color:#3b4d65;line-height:1.55}
.check-label input{margin:0;height:15px;min-height:15px;width:15px;accent-color:var(--blue);flex-shrink:0}
.flash-proof,.progress{background:#eff9f6;border-radius:5px;margin-top:12px;padding:9px 12px}
.programmer .file-changed{margin-top:12px}
.progress{display:flex;align-items:center;gap:12px;color:#1d53a1;background:#eef4ff;font-size:12px}
.progress progress{flex:1;accent-color:var(--blue);height:9px}
.rtt-set{display:flex;gap:9px;align-items:center;flex-wrap:wrap}
.rtt-set select,.rtt-set input{margin:0;height:33px;padding:5px 8px;width:auto;font-size:12px}
.rtt-set input{width:125px;min-width:0}
.rtt-set button{margin-left:auto;color:#2454a9;border-color:#b9ccec;min-height:33px}

.dialog-head{display:flex;align-items:center;justify-content:space-between}
.dialog-head h2{margin:0;font-size:18px}
.dialog-board{margin:6px 0 18px;color:var(--muted);font-size:12px}
.target-dialog{width:min(450px,calc(100% - 28px));max-height:calc(100dvh - 28px);overflow:auto;padding:23px;border:none;border-radius:10px;background:#fff;color:var(--ink);box-shadow:0 18px 70px #0f213849}
.target-dialog::backdrop{background:#0f213866}
.target-dialog dl{display:grid;grid-template-columns:auto 1fr;gap:9px 18px;font-size:13px;margin:18px 0;line-height:1.5}
.target-dialog dt{color:var(--muted)}.target-dialog dd{margin:0;overflow-wrap:anywhere}
.target-dialog .mono{font-size:12px}
.warning-text{background:#fff6e9;border-radius:6px;color:#8c4e0e;padding:11px 13px;line-height:1.65;font-size:13px;margin:15px 0 0}
.target-dialog .check-label{margin-top:15px}
.target-dialog .button-row{justify-content:flex-end;margin-top:20px}
.spinning{animation:rotating 1s linear infinite}
@keyframes rotating{to{transform:rotate(360deg)}}

@media(max-width:1100px){.target-workbench{gap:12px;grid-template-columns:322px minmax(0,1fr)}.target-column{gap:12px}.target-workbench .panel{padding:15px}.target-fields{gap:8px}.rtt-set{gap:6px}}
@media(min-width:801px) and (max-height:800px){
  .target-column{gap:10px}.target-column .panel{padding:12px 15px}
  .programmer .panel-title{margin-bottom:10px}.file-caption{display:none}
  .dropzone{min-height:88px;padding:9px 12px;gap:4px;margin-top:11px}
  .dropzone.loaded{display:grid;grid-template-columns:auto 1fr;gap:4px 8px;justify-items:start}
  .file-name,.digest{grid-column:1/-1;width:100%}.dropzone.loaded>span,.file-data{font-size:11px}
  .flash-actions{grid-template-columns:1fr 1fr;gap:8px;margin-top:11px}
  .flash-actions .button{min-height:34px;padding:6px 8px}
  .target-config p,.write-mode,.chip-size{margin-top:6px}.programmer .flash-proof{margin-top:8px;padding:6px 9px}
}
@media(max-width:800px){.target-workbench{grid-template-columns:minmax(0,1fr)}.target-column{gap:12px}.target-config .panel-title{gap:8px}.target-fields{gap:10px}}
@media(max-width:560px){.target-dialog{padding:18px}.rtt-set button{margin-left:0}.rtt-set select{flex:1}.target-workbench .panel{padding:14px}.target-fields select{padding:5px 6px}.chip-size{font-size:11px}}
</style>
