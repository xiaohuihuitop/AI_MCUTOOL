<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { AlertTriangle, Check, CheckCircle2, CircleHelp, Cpu, FileCode2, HardDriveDownload, LoaderCircle, Play, PlugZap, Power, RefreshCw, Square, UploadCloud, X } from 'lucide-vue-next'
import RttConsole from './RttConsole.vue'
import { api, type ImageInfo, type Job, type Snapshot } from './api'

type Profile = {name:string; flash_kib:number; ram_kib:number; pack:string; installed:boolean; levels_mv:number[]}
type Catalog = {profiles:Profile[]; max_size:number; clocks_hz:number[]}
type Action = 'enable'|'disable'|'flash'|'rtt'
const props = defineProps<{ state:Snapshot|null; live:boolean; canWrite:boolean; visible:boolean }>()
const catalog = ref<Catalog>(), fileInput = ref<HTMLInputElement>(), dialog = ref<HTMLDialogElement>()
const checking = ref(false), environment = ref('')
const target = ref(''), hz = ref(1000000), voltage = ref(0), supply = ref(false)
const image = ref<ImageInfo>(), reading = ref(false), dragging = ref(false), afterFlash = ref(false)
const channel = ref(0), manual = ref(false), address = ref(''), checked = ref(false)
const modal = ref<Action|null>(null), sending = ref(false), pending = ref(''), error = ref(''), fileError = ref('')
let upload = 0, confirmationKey = ''
const profile = computed(() => catalog.value?.profiles.find(row => row.name === target.value))
const device = computed(() => props.state?.device)
const board = computed(() => props.state?.device_state)
const swd = computed(() => board.value?.swd)
const usb = computed(() => props.state?.connection?.kind === 'usb')
const supported = computed(() => device.value?.hardware_revision === 'A3.4' &&
  device.value.capabilities?.includes('swd.configure') && device.value.capabilities?.includes('cmsis-dap.v2'))
const armed = computed(() => Boolean(props.state?.connected && supported.value && (swd.value?.voltage_mv || swd.value?.supply)))
const portKnown = computed(() => props.live && props.state?.connected && supported.value &&
  !props.state.device_state_stale && board.value?.device_id === device.value?.device_id &&
  board.value?.boot_id === device.value?.boot_id && swd.value && Number.isInteger(swd.value.revision) &&
  typeof swd.value.supply === 'boolean' && Number.isInteger(swd.value.voltage_mv))
const task = computed(() => {
  const t = props.state?.target
  return t?.request_id && t.device_id === device.value?.device_id && t.boot_id === device.value?.boot_id ? t : undefined
})
const active = computed(() => Boolean(task.value?.active))
// AI:同名程序重新编译后内容可能改变，只有摘要和目标都一致时才展示绿色校验结果。
const sameImage = computed(() => !!image.value && image.value.target === task.value?.target &&
  image.value.sha256 === task.value?.image?.sha256)
const busy = computed(() => sending.value || !!pending.value || reading.value || checking.value)
const portLocked = computed(() => active.value || busy.value || swd.value?.dap_active)
const voltageOptions = [1800,3300,5000]
const levels = computed(() => voltageOptions.filter(value => profile.value?.levels_mv.includes(value) &&
  (!supported.value || device.value?.swd?.levels_mv?.includes(value))))
const clocks = computed(() => catalog.value?.clocks_hz.filter(value => !supported.value ||
  device.value?.swd?.clocks_hz?.includes(value)) ?? [])
const powerConflict = computed(() => supply.value && (board.value?.power !== 'off' || board.value?.charge !== false))
const access = computed(() => {
  if (!props.live || !props.state?.connected) return '可先选型号和程序。使用调试口时，请通过 USB 连接 A3.4 工具板。'
  if (!supported.value) return '当前工具板未提供 SWD 功能。可离线检查程序，原有测量和控制可继续使用。'
  if (!usb.value) return '请通过 USB 连接这块工具板，Wi-Fi 不承载 SWD。'
  if (!portKnown.value) return '调试口状态未更新，请核对连接。'
  if (!props.canWrite) return '当前仅观察。操作调试口前请先取得操作权。'
  if (!active.value && swd.value.dap_active) return '调试接口由其他程序占用，请先退出调试会话。'
  if (board.value?.power_switching || board.value?.output_sequence_id || board.value?.charge_cycle_id) return '请先结束正在运行的供电时序。'
  return ''
})
const canEnable = computed(() => !access.value && !portLocked.value && !!profile.value && !armed.value &&
  levels.value.includes(voltage.value) && swd.value?.can_enable && !powerConflict.value &&
  (!supply.value || device.value?.swd?.vcc_supported))
const canDisable = computed(() => usb.value && portKnown.value && props.canWrite && armed.value && !portLocked.value)
const ready = computed(() => !access.value && !portLocked.value && armed.value && swd.value?.ready &&
  swd.value?.target === target.value && profile.value?.installed && clocks.value.includes(hz.value))
const addressValue = computed(() => manual.value ? Number(address.value) : null)
const validRtt = computed(() => !manual.value || (/^0x[0-9a-f]{8}$/i.test(address.value) && addressValue.value! % 4 === 0 &&
  addressValue.value! >= 0x20000000 && addressValue.value! + 24 * (2 + channel.value) <= 0x20000000 + (profile.value?.ram_kib ?? 0) * 1024))
const canFlash = computed(() => ready.value && image.value?.target === target.value && (!afterFlash.value || validRtt.value))
const contextKey = computed(() => [props.state?.instance_id,device.value?.device_id,device.value?.boot_id,swd.value?.revision].join('/'))
const stageText: Record<string,string> = {connecting:'连接目标',halting:'复位并暂停',writing:'擦除与写入',verifying:'回读校验',
  starting:'复位运行',locating:'查找 RTT 控制块',listening:'正在接收 RTT',stopping:'正在停止接收',stopped:'接收已停止',done:'烧录完成',failed:'操作失败',unknown:'结果未知'}
const stage = computed(() => task.value?.stage ?? 'idle')
const title = computed(() => modal.value === 'flash' ? '确认在线烧录' : modal.value === 'disable' ? '关闭调试口' : '启用调试口')
const wiring = computed(() => supply.value ? '由 J19 供电，请断开目标板的其他电源。负载预算 100 mA，无 100 mA 限流保护。' : '目标自供电，J19 的 VCC 悬空，调试地与目标板共地。')
const confirmVoltage = computed(() => modal.value === 'enable' && voltage.value !== 3300)

/** AI:显示固定宽度的 32 位地址。@param n 地址。@returns 十六进制文本。 */
function hex(n:number) { return '0x'+n.toString(16).toUpperCase().padStart(8,'0') }
/** AI:时钟仅表示主机请求上限。@param n 频率。@returns 带单位文本。 */
function clock(n:number) { return n < 1000000 ? (n/1000)+' kHz' : (n/1000000)+' MHz' }
/** AI:按明确的毫伏档位显示。@param n 电平。@returns 电压文本。 */
function volts(n:number) { return (n / 1000)+' V' }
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
  confirmationKey = contextKey.value
  checked.value = false; modal.value = action
  dialog.value?.showModal()
}
/** AI:关闭确认框，不产生设备请求。@returns 无。 */
function dismiss() { dialog.value?.close(); modal.value = null }
/** AI:一次提交后按原请求号等待推送结果，响应中断不自动重发。@param action 操作类型。@returns 无。 */
async function submit(action:Action) {
  if (busy.value || !props.canWrite || (action !== 'rtt' && confirmationKey !== contextKey.value)) return
  if (action === 'flash' && !canFlash.value || action === 'rtt' && (!ready.value || !validRtt.value) ||
    action === 'enable' && (!canEnable.value || (confirmVoltage.value && !checked.value)) ||
    action === 'disable' && !canDisable.value) return
  dismiss()
  const base = {device_id:device.value!.device_id,boot_id:device.value!.boot_id,swd_revision:swd.value.revision}
  const enable = action === 'enable', setup = enable || action === 'disable'
  const method = setup ? 'swd.configure' : action === 'flash' ? 'target.flash' : 'target.rtt'
  const params = setup ? {...base,target:enable ? target.value : '', voltage_mv:enable ? voltage.value : 0,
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
watch(target, () => { removeImage(); environment.value = ''; if (!armed.value) voltage.value = 0 })
watch(contextKey, () => {
  if (modal.value) dismiss()
  if (armed.value) {
    target.value = swd.value.target
    voltage.value = swd.value.voltage_mv; supply.value = swd.value.supply
  } else {
    voltage.value = 0; supply.value = false
  }
}, {immediate:true})
watch(() => props.state?.instance_id, () => { pending.value = ''; removeImage() })
watch(() => props.live, value => { if (!value && modal.value) dismiss() })
watch(() => task.value?.request_id, () => {
  if (task.value?.rtt) {
    channel.value = task.value.rtt.channel
    manual.value = task.value.rtt.address !== null
    address.value = manual.value ? hex(task.value.rtt.address!) : ''
  }
}, {immediate:true})
onMounted(loadProfiles)
</script>

<template>
  <div class="target-workbench">
    <div v-if="error" class="alert error target-message" role="alert">
      <AlertTriangle :size="16"/><span>{{error}}</span>
      <button class="icon-button push-right" aria-label="关闭调试提示" @click="error=''"><X :size="16"/></button>
    </div>
    <section class="panel target-config" aria-label="目标与调试口">
      <div class="panel-title">
        <h2><Cpu :size="18"/>目标与调试口</h2>
        <span class="badge" :class="{teal:portKnown && armed && swd?.ready}">{{!props.state?.connected ? '未连接' : !supported ? '不支持' : !portKnown ? '状态未更新' : armed ? swd.ready ? '已启用' : '未就绪' : '未启用'}}</span>
      </div>
      <div class="target-fields">
        <label>目标型号
          <select v-model="target" :disabled="armed || portLocked" aria-label="目标型号">
            <option value="">请选择芯片型号</option>
            <option v-for="p in catalog?.profiles" :key="p.name" :value="p.name">{{p.name}}</option>
          </select>
        </label>
        <div class="chip-size" v-if="profile">Flash {{profile.flash_kib}} KiB <span>·</span> RAM {{profile.ram_kib}} KiB
          <button v-if="profile.installed" class="text-button" :disabled="busy || active" @click="checkEnvironment">{{checking?'检查中…':'检查环境'}}</button>
        </div>
        <p class="file-ok" v-if="environment"><CheckCircle2 :size="14"/>{{environment}}</p>
        <p class="hint amber" v-if="profile && !profile.installed">请安装 Keil 芯片包 {{profile.pack}}。<button class="text-button" @click="loadProfiles">重新检查</button></p>
        <button v-if="!catalog && error" class="text-button" @click="loadProfiles"><RefreshCw :size="14"/>重新加载型号</button>
        <label>SWD 时钟上限
          <select v-model="hz" :disabled="portLocked" aria-label="SWD 时钟上限">
            <option v-if="!clocks.includes(hz)" :value="hz" disabled>请重新选择时钟</option>
            <option v-for="n in clocks" :key="n" :value="n">{{clock(n)}}</option>
          </select>
        </label>
      </div>
      <div class="divider"/>
      <div class="port-heading"><PlugZap :size="16"/>J19 接线与供电</div>
      <div class="source segmented">
        <button :disabled="armed || portLocked" :class="{selected:!supply}" :aria-pressed="!supply" @click="supply=false">目标自供电</button>
        <button :disabled="armed || portLocked || (supported && !device?.swd?.vcc_supported)" :class="{selected:supply}" :aria-pressed="supply" @click="supply=true">J19 供电</button>
      </div>
      <div class="voltage-label">调试电平<span>手动选择</span></div>
      <div class="voltage-row">
        <button v-for="n in voltageOptions" :key="n" :class="{selected:n===voltage}" :aria-pressed="n===voltage"
          :disabled="portLocked || armed || !levels.includes(n)" @click="voltage=n">{{volts(n)}}</button>
      </div>
      <div class="pinout">
        <div class="pins" aria-label="J19 从上到下的引脚">
          <div v-for="(pin,i) in ['VCC','DIO','CLK','RST','GND']" :key="pin" :class="{vcc:!i && supply, unused:!i && !supply}">
            <i></i><b>{{pin}}</b>
          </div>
        </div>
        <div class="pin-text"><strong>元件面朝上，天线在上</strong><p>{{wiring}}</p></div>
      </div>
      <p v-if="access" class="hint"><CircleHelp :size="14"/>{{access}}</p>
      <p v-else-if="!armed && powerConflict" class="hint amber">使用 J19 供电前，请关闭主供电和充电通路。</p>
      <p v-else-if="!armed && !swd?.can_enable" class="hint amber">请等待调试口放电完成。</p>
      <p v-else-if="!armed" class="hint">请按目标板的 I/O 电压选档，工具板无法自动检测。</p>
      <p v-else class="hint">已选 {{volts(swd.voltage_mv)}} · {{swd.supply?'VCC 输出已开启':'VCC 输出关闭'}}。换档前先关闭调试口。</p>
      <div class="port-actions">
        <button v-if="!armed" class="button full" :disabled="!canEnable" @click="confirm('enable')"><Power :size="15"/>启用调试口</button>
        <button v-else class="button full" :disabled="!canDisable" @click="confirm('disable')"><Power :size="15"/>关闭调试口</button>
      </div>
    </section>
    <div class="target-main">
      <section class="panel programmer" aria-label="在线烧录">
        <div class="panel-title">
          <h2><HardDriveDownload :size="18"/>在线烧录</h2>
          <span v-if="task?.image && active && !task?.flash" class="badge">{{stageText[stage]}}</span>
          <span v-else-if="image" class="file-ok"><CheckCircle2 :size="14"/>文件检查通过</span>
          <span v-else class="hint">写入被测设备主 Flash</span>
        </div>
        <input ref="fileInput" type="file" accept=".hex,.bin,.elf,.axf" hidden
          @change="choose(($event.target as HTMLInputElement).files)"/>
        <div class="dropzone" :class="{dragging,loaded:image}" @dragover.prevent="dragging=true" @dragleave="dragging=false" @drop.prevent="choose($event.dataTransfer?.files ?? null)">
          <div class="file-icon"><component :is="reading?LoaderCircle:image?FileCode2:UploadCloud" :size="22" :class="{spinning:reading}"/></div>
          <div v-if="image" class="file-info">
            <strong :title="image.filename">{{image.filename}}</strong>
            <span>{{image.size.toLocaleString()}} B · {{image.segments}} 段 · <span class="mono">{{hex(image.start)}} – {{hex(image.end)}}</span></span>
            <span class="mono digest" :title="image.sha256">SHA-256 {{image.sha256.slice(0,16)}}…</span>
          </div>
          <div v-else class="file-info">
            <strong>{{reading?'正在检查文件…':profile?'拖入固件或选择文件':'先选择目标型号'}}</strong>
            <span>BIN、HEX、ELF、AXF · 最大 8 MiB</span>
          </div>
          <button class="button compact-button" :disabled="!profile || active || busy" @click="fileInput?.click()">{{image?'重新选择':'选择文件'}}</button>
          <button v-if="image" class="icon-button" :disabled="active || busy" aria-label="移除文件" @click="removeImage"><X :size="15"/></button>
        </div>
        <p v-if="fileError" class="inline-error" role="alert">{{fileError}}</p>
        <div class="flash-actions">
          <label class="check-label"><input v-model="afterFlash" type="checkbox" :disabled="active || busy"/>烧录后接收 RTT</label>
          <span class="write-mode">按扇区擦写 · 回读校验 · 复位运行</span>
          <button class="button primary" :disabled="!canFlash" @click="confirm('flash')"><HardDriveDownload :size="16"/>开始烧录</button>
        </div>
        <div v-if="active && task?.image && !task.flash" class="progress" role="status">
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
      <RttConsole :task="task" :runtime="state?.instance_id" :live="live" :visible="visible">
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
    </div>

    <dialog ref="dialog" class="target-dialog" aria-labelledby="target-dialog-title" @cancel="modal=null">
      <h2 id="target-dialog-title">{{title}}</h2>
      <dl>
        <dt>工具板</dt><dd class="mono">{{device?.device_id}}</dd>
        <dt>目标芯片</dt><dd>{{target}}</dd>
        <dt>调试口</dt><dd>{{volts(voltage)}} · {{supply?'J19 供电':'目标自供电'}}</dd>
        <template v-if="modal==='flash' && image">
          <dt>程序文件</dt><dd>{{image.filename}}</dd>
          <dt>写入范围</dt><dd class="mono">{{hex(image.start)}} – {{hex(image.end)}} · {{image.size.toLocaleString()}} B</dd>
          <dt>SHA-256</dt><dd class="mono">{{image.sha256}}</dd>
          <dt>时钟上限</dt><dd>{{clock(hz)}}</dd>
          <dt v-if="afterFlash">烧录后</dt><dd v-if="afterFlash">接收 RTT · CH {{channel}} · {{manual?address:'自动搜索 RAM'}}</dd>
        </template>
      </dl>
      <p class="warning-text" v-if="modal==='flash'">将覆盖被测设备的程序。请核对芯片完整料号、容量和文件，烧录期间保持供电和 USB 连接。</p>
      <p class="warning-text" v-else-if="modal==='disable'">{{supply?'关闭后将切断 J19 对外供电，目标板会断电。':'关闭后调试信号停止驱动，目标板保持自供电。'}}</p>
      <template v-else>
        <p class="warning-text">{{wiring}} 请核实板上所有器件与 I/O 均适用 {{volts(voltage)}}。</p>
        <label v-if="confirmVoltage" class="check-label"><input type="checkbox" v-model="checked"/>{{voltage===5000?'已核对目标板供电及调试引脚均允许 5 V':'已按完整料号确认支持 1.8 V，并核对目标端实际电压'}}</label>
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
.target-workbench{display:grid;grid-template-columns:clamp(280px,26%,344px) minmax(0,1fr);gap:16px;align-items:start}
.target-main{display:grid;min-width:0;gap:16px}
.target-message{grid-column:1/-1;margin:0;overflow-wrap:anywhere}
.target-config .panel-title,.programmer .panel-title{margin-bottom:15px}
.target-config label,.target-config p,.target-config .hint,.programmer .hint{margin:0}
.target-fields{display:grid;gap:12px}
.target-fields select{margin-top:6px;height:37px}
.chip-size{display:flex;gap:9px;align-items:center;color:var(--muted);font-size:12px;margin-top:-5px!important}
.chip-size span{color:#8197ad}
.chip-size button{margin-left:auto;font-size:12px}
.source button.selected:disabled,.target-fields select:disabled,.rtt-set select:disabled{opacity:1;color:#405369}
.source button.selected:disabled{color:#1e54bb}
.divider{height:1px;background:var(--line);margin:19px -18px 16px}
.port-heading{display:flex;gap:7px;align-items:center;font-size:14px;font-weight:600;margin-bottom:11px}
.port-heading svg,.panel-title h2 svg{color:var(--blue)}
.source button{flex:1;min-height:29px;font-size:12px;padding:6px 2px}
.voltage-label{display:flex;align-items:center;justify-content:space-between;color:var(--muted);font-size:12px;margin:14px 0 7px}
.voltage-label span{font-size:11px}
.voltage-row{display:flex;gap:7px}
.voltage-row button{flex:1;border:1px solid #d7e1ea;background:white;font-size:13px;color:var(--ink);padding:8px 4px;border-radius:5px}
.voltage-row button.selected{border-color:var(--blue);color:#184fbe;background:#eef4ff;font-weight:600;opacity:1}
.pinout{display:flex;align-items:center;gap:15px;background:#f5f8fb;border:1px solid #e7edf4;margin:15px 0 12px;padding:13px;border-radius:6px}
.pins{padding-left:3px;flex:none}
.pins div{position:relative;height:19px;display:flex;align-items:center;gap:12px;font:11px Consolas,monospace;padding-left:4px}
.pins div:before{content:'';position:absolute;left:0;width:17px;height:100%;background:#2c4059}
.pins div:first-child:before{border-radius:3px 3px 0 0}
.pins div:last-child:before{border-radius:0 0 3px 3px}
.pins i{position:relative;border:2px solid #e6b76c;border-radius:50%;width:9px;height:9px;background:#0f2138}
.pins div:first-child i{border-radius:1px}
.pins .unused{color:#7c899a}.pins .unused i{border-color:#95a7bd}
.pins .vcc{color:#b35312}
.pin-text{border-left:1px solid #dce5ef;padding-left:13px;font-size:12px;line-height:1.65}
.pin-text p{margin:5px 0 0;color:var(--muted)}
.target-config .hint{overflow-wrap:anywhere}
.target-config .hint svg{margin-top:3px}
.port-actions{margin-top:14px}
.port-actions .button{border-color:#b5c9ef;color:#2155b9}
.dropzone{display:flex;align-items:center;gap:13px;min-height:88px;border:1px dashed #b8c8db;background:#f8fafd;padding:14px 16px;border-radius:7px}
.dropzone.loaded{border-style:solid;border-color:#dbe4ef}
.dropzone.dragging{border-color:var(--blue);background:#edf4ff}
.dropzone.dragging>*{pointer-events:none}
.file-info{min-width:0;flex:1;display:grid;gap:4px}
.file-info strong{font-weight:600;font-size:14px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.file-info span{font-size:12px;color:var(--muted);overflow-wrap:anywhere}
.file-info .digest{font-size:11px}
.file-icon{width:42px;height:42px;border-radius:8px;display:grid;place-items:center;background:#e7efff;color:var(--blue);flex:none}
.file-ok,.flash-proof{display:flex;gap:6px;font-size:12px;align-items:center;color:#087968;overflow-wrap:anywhere}
.flash-actions{margin-top:13px;display:flex;align-items:center;gap:14px;flex-wrap:wrap}
.flash-actions .button{margin-left:auto}
.write-mode{margin-left:auto;color:var(--muted);font-size:12px}
.check-label{display:flex;align-items:center;gap:7px;margin:0;cursor:pointer;color:#3b4d65;line-height:1.55}
.check-label input{margin:0;height:15px;width:15px;accent-color:var(--blue);flex-shrink:0}
.flash-proof,.progress{background:#eff9f6;border-radius:5px;margin-top:12px;padding:9px 12px}
.programmer .file-changed{margin-top:12px}
.progress{display:flex;align-items:center;gap:12px;color:#1d53a1;background:#eef4ff;font-size:12px}
.progress progress{flex:1;accent-color:var(--blue);height:9px}
.rtt-set{display:flex;gap:9px;align-items:center;flex-wrap:wrap}
.rtt-set select,.rtt-set input{margin:0;height:33px;padding:5px 8px;width:auto;font-size:12px}
.rtt-set input{width:125px;min-width:0}
.rtt-set button{margin-left:auto;color:#2454a9;border-color:#b9ccec;min-height:33px}
.target-dialog{max-width:min(460px,calc(100% - 28px));padding:23px;border:none;border-radius:10px;background:#fff;color:var(--ink);box-shadow:0 18px 70px #0f213849}
.target-dialog::backdrop{background:#0f213866}
.target-dialog dl{display:grid;grid-template-columns:auto 1fr;gap:9px 18px;font-size:13px;margin:18px 0;line-height:1.5}
.target-dialog dt{color:var(--muted)}.target-dialog dd{margin:0;overflow-wrap:anywhere}
.target-dialog .mono{font-size:12px}
.warning-text{background:#fff6e9;border-radius:6px;color:#8c4e0e;padding:11px 13px;line-height:1.65;font-size:13px}
.target-dialog .check-label{margin-top:15px}
.target-dialog .button-row{justify-content:flex-end;margin-top:20px}
.spinning{animation:rotating 1s linear infinite}
@keyframes rotating{to{transform:rotate(360deg)}}
@media(max-width:1100px){.write-mode{display:none}.dropzone{padding:12px}.target-workbench,.target-main{gap:13px}}
@media(max-width:840px){.target-workbench{grid-template-columns:1fr}.target-fields{grid-template-columns:1fr 1fr}.chip-size{grid-row:2;grid-column:1/-1}.pin-text{flex:1}.pinout{gap:20px}.rtt-set{gap:6px}}
@media(max-width:560px){.target-fields{grid-template-columns:1fr}.chip-size{grid-column:1}.file-icon{display:none}.dropzone{flex-wrap:wrap;gap:8px}.file-info{flex-basis:100%}.flash-actions{gap:6px}.flash-actions .button{font-size:12px;padding:7px 9px}.divider{margin-inline:-14px}.programmer .panel-title .hint{font-size:11px}.target-dialog{padding:18px}.rtt-set button{margin-left:0}.rtt-set select{flex:1}}
</style>
