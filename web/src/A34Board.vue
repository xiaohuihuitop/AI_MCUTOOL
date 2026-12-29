<script setup lang="ts">
import { computed } from 'vue'
import { PlugZap, Power, Terminal } from 'lucide-vue-next'
import type { Snapshot } from './api'
import { currentPort, currentTask, clock, liveTask, stageText, transportName, volts } from './swio'

const props = defineProps<{snapshot:Snapshot|null; board:Record<string,any>|null; keyMask:number|null; direction:number}>()
// AI:使用 A3.4 下单版正面原图，所有指示坐标均为该图的像素，板上方为天线。
const face = new URL('./assets/a34-front.png', import.meta.url).href
const keys = [318,451,583,715,848], inputs = [981,1113,1245,1377]
const terminals = [{x:477,label:'可调输入'},{x:712,label:'电池输入'},{x:966,label:'供电输出'},
  {x:1213,label:'充电输出'},{x:1545,label:'充电输入'}]
const port = computed(() => currentPort(props.snapshot, !!props.board))
const enabled = computed(() => Boolean(port.value?.voltage_mv || port.value?.supply))
const portState = computed(() => !port.value ? 'unknown' : enabled.value ? 'on' : 'off')
const task = computed(() => currentTask(props.snapshot))
const running = computed(() => liveTask(props.snapshot, !!props.board))
const transport = computed(() => props.board && transportName(props.snapshot?.connection?.kind) || '—')
const portTitle = computed(() => {
  if (!port.value) return props.snapshot?.connected ? '状态未更新' : '未连接'
  if (!enabled.value) return port.value.can_enable ? '已关闭' : '放电中'
  return port.value.ready ? '已开启' : '未就绪'
})
const activity = computed(() => {
  if (!port.value) return '—'
  if (task.value?.active) return running.value ? stageText[task.value.stage] : '状态未更新'
  if (port.value.dap_active) return '其他程序占用'
  if (!enabled.value) return '未启用'
  return port.value.ready ? '空闲' : '未就绪'
})
const powerNames:Record<string,string> = {off:'已关闭',battery:'真实电池',external:'可调电源'}
const routes = computed(() => {
  const power = props.board?.power, charge = props.board?.charge
  const known = Object.hasOwn(powerNames, power)
  const supply = power === 'battery' || power === 'external'
  return [
    {id:'external', d:'M477 1618V1670H966V1618', known, on:power==='external', dir:props.direction},
    {id:'battery', d:'M712 1618V1644H966V1618', known, on:power==='battery', dir:props.direction},
    {id:'supply', d:'M966 1618V1730', known, on:supply, dir:props.direction},
    {id:'charge', d:'M1545 1618V1652H1213V1730', known:typeof charge==='boolean', on:charge===true, dir:0}
  ]
})
</script>

<template>
  <div class="a34-layout">
    <div class="board-face">
      <svg viewBox="10 20 2180 1840" role="img" aria-label="A3.4 元件面，左侧为通信 Type-C，右下为充电输入">
        <defs>
          <!-- AI:沿板框、天线和两个外伸 Type-C 口裁出显示区域，原始制板预览保持不变。 -->
          <clipPath id="a34-outline">
            <path d="M377 245H471V157H737V245H1790V1614H1613V1621H1479V1614H377V877H370V745H377Z"/>
          </clipPath>
        </defs>
        <image :href="face" width="2160" height="1781" clip-path="url(#a34-outline)"/>
        <g :data-swio="portState" class="swio-pin">
          <rect x="895" y="294" width="65" height="207" rx="10" class="highlight"/>
          <path d="M928 291V189L880 141" class="lead"/>
          <text x="868" y="112" text-anchor="middle">SWIO</text>
        </g>
        <g>
          <path d="M1040 330V189L1082 141" class="lead"/>
          <text x="1114" y="112" text-anchor="middle">UART</text>
        </g>
        <g>
          <path d="M240 811H368" class="lead"/>
          <text x="159" y="790" text-anchor="middle">Type-C</text>
          <text x="159" y="862" text-anchor="middle">供电 / 通信</text>
        </g>
        <g v-for="(y,k) in keys" :key="k" :transform="'translate(0 '+y+')'" :data-key="k+1"
           :data-contact="keyMask===null?'unknown':(keyMask & (1<<k))?'closed':'open'">
          <rect v-if="keyMask!==null && (keyMask & (1<<k))" x="1652" y="-61" width="141" height="122" rx="7" class="highlight"/>
          <path d="M1794 0H1835 M1940 0H1970" class="lead"/>
          <text v-if="keyMask===null" x="1888" y="17" text-anchor="middle">?</text>
          <path v-else :d="(keyMask & (1<<k))?'M1835 0H1940':'M1835 0L1930 -36'" class="blade"/>
          <circle cx="1835" r="10"/><circle cx="1940" r="10"/>
          <text x="1996" y="18">KEY{{k+1}}</text>
        </g>
        <g v-for="(y,i) in inputs" :key="y" :transform="'translate(0 '+y+')'">
          <path d="M1794 0H1920" class="lead"/>
          <text x="1950" y="18">AIN{{i+1}}</text>
        </g>
        <g v-for="pin in terminals" :key="pin.x">
          <path :d="'M'+pin.x+' 1620v110'" class="lead"/>
          <text :x="pin.x" y="1795" text-anchor="middle">{{pin.label}}</text>
        </g>
        <g v-for="p in routes" :key="p.id" :data-route="p.id" :data-state="!p.known?'unknown':p.on?'on':'off'">
          <path :d="p.d" class="route"/>
          <path v-if="p.on && p.dir" :d="p.d" class="flow" :class="{reverse:p.dir<0}"/>
        </g>
      </svg>
    </div>
    <div class="status-column">
      <section class="status-block swio-status" aria-label="SWIO 实时状态">
        <h3><PlugZap :size="17"/>SWIO 调试口 <span class="badge" :class="{teal:port?.ready && enabled}">{{portTitle}}</span></h3>
        <dl>
          <dt>工具连接</dt><dd>{{transport}}</dd>
          <dt>调试电平</dt><dd>{{port?.voltage_mv ? volts(port.voltage_mv) : '—'}}</dd>
          <dt>供电方式</dt><dd>{{!port?'—':port.supply?'调试口供电':enabled?'目标自供电':'未启用'}}</dd>
          <dt>VCC 输出</dt><dd :class="{sourcing:port?.supply}">{{!port?'—':port.supply?'已开启':'已关闭'}}</dd>
          <dt>目标型号</dt><dd class="mono">{{port?.target || '—'}}</dd>
          <dt>时钟上限</dt><dd>{{running && task?.hz ? clock(task.hz) : '—'}}</dd>
        </dl>
      </section>
      <section class="status-block" aria-label="调试活动">
        <h3><Terminal :size="17"/>调试活动</h3>
        <dl>
          <dt>当前状态</dt><dd :class="{working:running}">{{activity}}<span v-if="running && task && ['writing','verifying'].includes(task.stage)"> · {{task.percent}}%</span></dd>
          <template v-if="running && task?.stage==='listening'">
            <dt>RTT 上行</dt><dd class="mono">CH {{task.rtt?.channel}} · {{(task.received??0).toLocaleString()}} B</dd>
          </template>
          <template v-if="running && task?.image"><dt>程序文件</dt><dd>{{task.image.filename}}</dd></template>
          <template v-if="running && task?.flash"><dt>回读校验</dt><dd>通过 · {{task.flash.verified_bytes.toLocaleString()}} B</dd></template>
        </dl>
      </section>
      <section class="status-block" aria-label="主供电与充电状态">
        <h3><Power :size="17"/>供电与充电</h3>
        <dl>
          <dt>主供电</dt><dd>{{board && powerNames[board.power] || '—'}}</dd>
          <dt>充电通路</dt><dd>{{typeof board?.charge!=='boolean'?'—':board.charge?'已接通':'已关闭'}}</dd>
        </dl>
      </section>
    </div>
  </div>
</template>

<style scoped>
.a34-layout{display:grid;grid-template-columns:minmax(0,1fr) clamp(282px,30%,390px);gap:20px}
.board-face{background:#f3f6fb;border-radius:7px;display:flex;justify-content:center;align-items:center;min-width:0}
svg{display:block;width:100%;max-height:clamp(450px,58dvh,665px)}
text{font-family:inherit;font-size:49px;font-weight:600;fill:#405570}
path,.highlight,circle{fill:none;stroke:#8698ae;stroke-width:5;stroke-linejoin:round;stroke-linecap:round}
circle{fill:#f3f6fb}
.blade{stroke-width:9}
.highlight{stroke:#c6dbed;stroke-dasharray:10 8;stroke-width:7}
[data-swio=on] text,[data-contact=closed] text{fill:#037558}
[data-swio=on] .lead,[data-contact=closed] :is(.lead,.blade,circle){stroke:#078568;stroke-width:9}
[data-swio=on] .highlight,[data-contact=closed] .highlight{stroke:#47fbc1;stroke-width:9;fill:#13d8944f;stroke-dasharray:none}
[data-state=unknown] .route,[data-contact=unknown] .lead{stroke-dasharray:9 12}
[data-state=on] .route{stroke:#068767;stroke-width:14}
[data-route=charge][data-state=on] .route{stroke:#c07c21}
.flow{stroke:#cbf9e9;stroke-width:7;stroke-dasharray:20 36;animation:route-flow 1s linear infinite}
.reverse{animation-direction:reverse}
@keyframes route-flow{to{stroke-dashoffset:-56}}
@media(prefers-reduced-motion:reduce){.flow{animation:none}}
.status-column{display:flex;flex-direction:column;padding:0 4px;gap:17px;min-width:0;justify-content:center}
.status-block{padding:0 0 17px;border-bottom:1px solid var(--line)}
.status-block:last-child{border-bottom:0;padding-bottom:0}
.status-block h3{margin:0 0 14px;display:flex;align-items:center;gap:7px;font-size:14px;color:var(--ink)}
.status-block h3 svg{color:var(--blue);width:17px;height:17px}
.status-block h3 .badge{margin-left:auto}
dl{display:grid;grid-template-columns:auto minmax(0,1fr);margin:0;gap:10px 14px;font-size:13px;line-height:1.5}
dt{color:var(--muted)}
dd{margin:0;text-align:right;overflow-wrap:anywhere;color:var(--ink)}
dd.working{color:#037558}dd.sourcing{color:#a4530c;font-weight:600}
@media(max-width:1024px){.a34-layout{gap:13px;grid-template-columns:minmax(0,1fr) 254px}.status-column{padding:0 2px;gap:12px}.status-block{padding-bottom:12px}dl{gap:8px 10px;font-size:12px}}
@media(max-width:800px){.a34-layout{grid-template-columns:minmax(0,1fr)}.status-column{display:grid;grid-template-columns:1fr 1fr;align-items:start;gap:16px 24px}.swio-status{grid-row:span 2;border:0;padding:0}}
@media(max-width:560px){.status-column{display:flex;align-items:stretch;gap:14px}.swio-status{border-bottom:1px solid var(--line);padding-bottom:14px}.board-face text{font-size:56px}dl{font-size:13px}}
</style>
