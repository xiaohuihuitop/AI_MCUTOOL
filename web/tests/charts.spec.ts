import { test, expect, type Page, type WebSocketRoute } from '@playwright/test'
import type { Job, Sample } from '../src/api'

/** AI:模拟中文Windows直接打开CSV时按编码标记识别UTF-8，否则按系统中文编码读取。@param bytes 实际导出字节。@returns 表格软件读取的文本。 */
function spreadsheetCsv(bytes: Uint8Array) {
  const utf8 = bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf
  return new TextDecoder(utf8 ? 'utf-8' : 'gbk').decode(bytes)
}

/** AI:构造明确标识的浏览器测量夹具，不访问真实设备。@param boot 当前启动标识。@param gap 是否注入电流缺口。@param end 最后采样秒数。@returns 状态及推送帧。 */
function fixture(boot='chart-boot',gap=false,end=120) {
  const samples:Sample[]=[]
  for(let tick=0;tick<=end*10;tick++) for(const [channel,value] of [['battery_v',3.9],['battery_i',.012],['ain1',3.3],['ain2',1.8],['ain3',5],['ain4',.003]] as const) {
    const t=tick/10
    const missing=gap&&channel==='battery_i'&&t===60
    samples.push({channel,value:missing?null:value,nominal:value,unit:channel==='battery_i'?'A':'V',quality:missing?'sensor_error':'uncalibrated',device_id:'CHART-TEST',boot_id:boot,cursor:samples.length+1,t_us:t*1e6})
  }
  const latest=Object.fromEntries(samples.slice(-6).map(row=>[row.channel,row]))
  const status={instance_id:'chart-runtime',connected:true,test_mode:true,device:{device_id:'CHART-TEST',boot_id:boot,measurement:{sample_rate_hz:10}},device_state:{power:'off',charge:false,keys_mask:0,uart:{}},device_state_stale:false,control:{owner:null,owner_active:false,revision:0,device_claimed:false},latest,jobs:[],clients:[],recording:{state:'idle',written_records:0},last_error:null}
  return {status:{...status,jobs:[] as Job[]},data:{measurements:{items:samples,lost:0},uart:{items:[],lost:0},events:{items:[],lost:0}}}
}

/** AI:隔离浏览器后台读取和推送，只提供显式测试样本。@param page 测试页面。@param gap 是否注入缺口。@returns 可发送后续启动数据的连接。 */
async function openChart(page:Page,gap=false) {
  const frame=fixture('chart-boot',gap)
  let socket:WebSocketRoute
  await page.route('**/api/sessions',route=>route.fulfill({json:{session_id:'chart-session',client_id:'chart-client'}}))
  await page.route('**/api/status',route=>route.fulfill({json:frame.status}))
  await page.route('**/api/ports',route=>route.fulfill({json:{ports:[]}}))
  await page.routeWebSocket('**/ws',ws=>{
    socket=ws
    ws.onMessage(message=>{
      // AI:首次登记才发送初始快照，后续续约不会把已推送的任务列表重置。
      if (typeof message==='string' && 'session_id' in JSON.parse(message)) ws.send(JSON.stringify(frame))
    })
  })
  await page.goto('/')
  await expect(page.locator('.header-meta')).toContainText('工具已连接')
  await expect(page.locator('[data-mode="battery"] .reading-number').first()).toContainText('3.900')
  return {send:(boot:string,end=120)=>socket.send(JSON.stringify(fixture(boot,false,end))), sendFrame:(next:ReturnType<typeof fixture>)=>socket.send(JSON.stringify(next))}
}

test('只读板图按已确认的设备、启动和数据时效绘制通路与触点', async ({page},testInfo) => {
  const writes: string[] = []
  page.on('request', request => {
    if (/\/api\/(commands|connect|control\/)/.test(request.url())) writes.push(request.url())
  })
  const stream = await openChart(page)
  await page.getByRole('button',{name:'操作记录',exact:true}).click()
  const panel = page.getByRole('region',{name:'工具板实时状态'})
  const key = (n:number) => panel.locator(`[data-key="${n}"]`)
  const route = (id:string) => panel.locator(`[data-route="${id}"]`)
  const frame = fixture('chart-boot',false,0)
  const control = {device_id:'CHART-TEST',boot_id:'chart-boot',power:'external',charge:false,keys_mask:5}
  Object.assign(frame.status.device_state,control)
  const current = frame.status.latest.battery_i
  Object.assign(current,{stale:false,age_ms:10,value:.012})
  stream.sendFrame(frame)
  await expect(key(1)).toHaveAttribute('data-contact','closed')
  await expect(key(3)).toHaveAttribute('data-contact','closed')
  await expect(key(2)).toHaveAttribute('data-contact','open')
  await expect(route('external')).toHaveAttribute('data-state','on')
  await expect(route('battery')).toHaveAttribute('data-state','off')
  await expect(route('charge')).toHaveAttribute('data-state','off')
  await expect(route('supply').locator('.flow')).toHaveCount(1)
  await panel.screenshot({path:testInfo.outputPath('板图-组合键.png')})
  // AI:按交付板元件面的实际顺序逐路激活，防止标签、触点位置和固件位号错配。
  let previousY = -Infinity
  for (let n = 1; n <= 5; n++) {
    frame.status.device_state.keys_mask = 1 << (n - 1)
    stream.sendFrame(frame)
    await expect(key(n)).toHaveAttribute('data-contact','closed')
    await expect(panel.locator('[data-contact="open"]')).toHaveCount(4)
    const box = await key(n).getByText(`KEY${n}`,{exact:true}).boundingBox()
    expect(box!.y).toBeGreaterThan(previousY)
    previousY = box!.y
  }
  Object.assign(frame.status.device_state,{keys_mask:2,power:'battery',charge:true})
  current.value=-.01
  stream.sendFrame(frame)
  await expect(key(2)).toHaveAttribute('data-contact','closed')
  await expect(key(1)).toHaveAttribute('data-contact','open')
  await expect(route('battery').locator('.flow.reverse')).toHaveCount(1)
  await expect(route('charge')).toHaveAttribute('data-state','on')
  for (const update of [{stale:true},{stale:false,quality:'sensor_error'},{quality:'uncalibrated',value:0},
                        {value:.01,boot_id:'old-boot'},{boot_id:'chart-boot',age_ms:3100}]) {
    Object.assign(current,update)
    stream.sendFrame(frame)
    await expect(route('supply').locator('.flow')).toHaveCount(0)
    await expect(route('battery')).toHaveAttribute('data-state','on')
  }
  Object.assign(frame.status.device_state,{keys_mask:0,power:'off',charge:false})
  stream.sendFrame(frame)
  await expect(panel.locator('[data-contact="open"]')).toHaveCount(5)
  await expect(route('supply')).toHaveAttribute('data-state','off')
  frame.status.device.boot_id='new-boot'
  stream.sendFrame(frame)
  await expect(panel.locator('[data-contact="unknown"]')).toHaveCount(5)
  Object.assign(frame.status.device_state,{boot_id:'new-boot'})
  frame.status.connected=false
  stream.sendFrame(frame)
  await expect(route('charge')).toHaveAttribute('data-state','unknown')
  await expect(panel.getByText('状态未更新')).toBeVisible()
  expect(writes).toEqual([])
})

test('观察者清空已结束操作后，待确认与在途任务仍能追踪，新操作正常出现', async ({page}) => {
  const stream = await openChart(page)
  const frame = fixture('chart-boot',false,0)
  const item = (id:string,state:string): Job => ({request_id:id,method:'power.select',state,actor:'测试',
    action_id:null,created_at:100,result:null,error:null})
  frame.status.jobs = [item('old1','succeeded'),item('old2','succeeded')]
  stream.sendFrame(frame)
  const tab = page.getByRole('button',{name:'操作记录',exact:true})
  await tab.click()
  const panel = page.locator('.activity-panel'), rows = panel.locator('.activity-row')
  const clear = panel.getByRole('button',{name:'清空显示'})
  await expect(rows).toHaveCount(2)
  await clear.click()
  await expect(rows).toHaveCount(0)
  stream.sendFrame(frame)
  await page.getByRole('button',{name:'供电与测量',exact:true}).click()
  await tab.click()
  await expect(rows).toHaveCount(0)
  frame.status.jobs.unshift(item('new','failed'),item('queued','accepted'),item('active','running'),item('uncertain','unknown'))
  stream.sendFrame(frame)
  await expect(rows).toHaveCount(4)
  await clear.click()
  await expect(rows).toHaveCount(3)
  await expect(panel).toContainText('2 项正在执行')
  frame.status.jobs[1].state='succeeded'
  frame.status.jobs[2].state='cancelled'
  frame.status.jobs[3].state='succeeded'
  stream.sendFrame(frame)
  await expect(rows).toHaveCount(3)
  await expect(panel).toContainText('0 项正在执行')
  await expect(clear).toBeEnabled()
})

for (const mode of ['battery','aux']) test(`${mode}滚轮缩放后新数据继续进入可见窗口`,async({page})=>{
  const stream=await openChart(page)
  if(mode==='aux') await page.getByRole('button',{name:'四路电压',exact:true}).click()
  const panel=page.locator(`[data-mode="${mode}"]`),chart=panel.locator('svg.measurement-chart')
  await chart.evaluate(el=>{const r=el.getBoundingClientRect(),hit=el.querySelector('[data-drag="time"]')!;el.dispatchEvent(new WheelEvent('wheel',{bubbles:true,cancelable:true,clientX:r.left+r.width/2,clientY:r.top+Number(hit.getAttribute('y'))+40,deltaY:-400}))})
  const low=Number(await chart.getAttribute('data-window-start')),high=Number(await chart.getAttribute('data-window-end'))
  stream.send('chart-boot',121)
  await expect(panel.locator('.waveform-state')).toContainText('0:02:01')
  await expect(chart).toHaveAttribute('data-window-end','121')
  expect(Number(await chart.getAttribute('data-window-end'))-Number(await chart.getAttribute('data-window-start'))).toBeCloseTo(high-low,5)
})

test('回看历史后可保留缩放回到实时，暂停后开始也恢复跟随',async({page})=>{
  const stream=await openChart(page),panel=page.locator('[data-mode="battery"]'),chart=panel.locator('svg.measurement-chart')
  await chart.evaluate(el=>{const r=el.getBoundingClientRect(),hit=el.querySelector('[data-drag="time"]')!;el.dispatchEvent(new WheelEvent('wheel',{bubbles:true,cancelable:true,clientX:r.left+r.width/2,clientY:r.top+Number(hit.getAttribute('y'))+40,deltaY:-600}))})
  const initialSpan=Number(await chart.getAttribute('data-window-end'))-Number(await chart.getAttribute('data-window-start'))
  const hit=await chart.locator('[data-drag="time"]').boundingBox();expect(hit).not.toBeNull()
  await page.mouse.move(hit!.x+hit!.width*.5,hit!.y+40);await page.mouse.down();await page.mouse.move(hit!.x+hit!.width*.7,hit!.y+40);await page.mouse.up()
  await expect(panel.getByRole('button',{name:'回到实时',exact:true})).toBeVisible()
  const historyEnd=await chart.getAttribute('data-window-end')
  stream.send('chart-boot',121)
  await expect(panel.locator('.waveform-state')).toContainText('0:02:01')
  await expect(chart).toHaveAttribute('data-window-end',historyEnd!)
  await panel.getByRole('button',{name:'回到实时',exact:true}).click()
  await expect(chart).toHaveAttribute('data-window-end','121')
  expect(121-Number(await chart.getAttribute('data-window-start'))).toBeCloseTo(initialSpan,5)
  await panel.getByRole('button',{name:'暂停显示'}).click();stream.send('chart-boot',122)
  await expect(chart).toHaveAttribute('data-window-end','121')
  await panel.getByRole('button',{name:'开始显示'}).click()
  await expect(chart).toHaveAttribute('data-window-end','122')
})

test('电池双轴、游标开关、完整区间统计及缩放保留区间',async({page},testInfo)=>{
  await openChart(page)
  const panel=page.locator('[data-mode="battery"]'),chart=panel.locator('svg.measurement-chart')
  await expect(panel.locator('.analysis-content')).toHaveCount(0)
  await panel.getByRole('switch',{name:'时间游标与统计'}).click()
  await expect(panel.locator('[data-stat="charge"]')).toHaveText('0.200000')
  await expect(panel.locator('[data-drag="a"]')).toHaveCount(1)
  await panel.getByLabel('A游标时间').fill('40')
  await panel.getByLabel('A游标时间').press('Tab')
  await expect(panel.locator('[data-stat="charge"]')).toHaveText('0.166667')
  await chart.evaluate(el=>{const r=el.getBoundingClientRect(),hit=el.querySelector('[data-drag="time"]')!;el.dispatchEvent(new WheelEvent('wheel',{bubbles:true,cancelable:true,clientX:r.left+r.width/2,clientY:r.top+Number(hit.getAttribute('y'))+50,deltaY:-400}))})
  await expect(chart).not.toHaveAttribute('data-window-start','0')
  await expect(panel.locator('[data-stat="charge"]')).toHaveText('0.166667')
  await panel.getByRole('switch',{name:'时间游标与统计'}).click()
  await expect(panel.locator('.analysis-content')).toHaveCount(0)
  await expect(panel.locator('[data-drag="a"]')).toHaveCount(0)
  await panel.getByRole('switch',{name:'时间游标与统计'}).click()
  await expect(panel.getByLabel('A游标时间')).toHaveValue('40.000')
  const labelsClear=await chart.evaluate(el=>{const labels=[...el.querySelectorAll<SVGTextElement>('.axis-title')].map(node=>node.getBBox());const handles=[...el.querySelectorAll<SVGGElement>('.cursor-hit')].map(node=>node.querySelectorAll('rect')[1].getBBox());return labels.every(label=>handles.every(handle=>label.y+label.height+4<=handle.y))})
  expect(labelsClear).toBe(true)
  await page.screenshot({path:testInfo.outputPath('电池游标统计-正式界面.png'),fullPage:true})
  await expect(panel.locator('details,.chart-help,.waveform-hint')).toHaveCount(0)
  const summary=await panel.locator('.analysis-grid').evaluate(el=>[...el.children].map(node=>node.getBoundingClientRect().width))
  expect(Math.max(...summary)).toBeLessThanOrEqual(321)
  await page.getByRole('button',{name:'操作记录',exact:true}).click()
  await expect(page.getByRole('heading',{name:'操作记录',exact:true})).toBeVisible()
})

test('缺口不产生伪电量，换启动不沿用旧游标或暂停历史',async({page})=>{
  const stream=await openChart(page,true),panel=page.locator('[data-mode="battery"]')
  await panel.getByRole('switch',{name:'时间游标与统计'}).click()
  await expect(panel.locator('[data-stat="charge"]')).toHaveText('—')
  await expect(panel.locator('.analysis-warning')).toBeVisible()
  await panel.getByRole('button',{name:'暂停显示'}).click()
  stream.send('next-boot')
  await expect(panel.getByRole('button',{name:'暂停显示'})).toBeVisible()
  await expect(panel.locator('[data-stat="charge"]')).toHaveText('0.200000')
})

test('四路电压刷新读数时可逐键输入每格电压和负偏移',async({page})=>{
  const stream=await openChart(page)
  await page.getByRole('button',{name:'四路电压',exact:true}).click()
  const panel=page.locator('[data-mode="aux"]')
  const scale=panel.getByLabel('AIN1每格电压',{exact:true}),offset=panel.getByLabel('AIN1上下偏移',{exact:true})
  const reading=panel.locator('.reading-number').first(),axis=panel.locator('.axis-status')
  const frame=fixture('chart-boot',false,0)
  await scale.click()
  await scale.press('ControlOrMeta+a')
  await scale.press('0')
  frame.status.latest.ain1.value=3.21
  stream.sendFrame(frame)
  await expect(reading).toContainText('3.210')
  await expect(scale).toHaveValue('0')
  await scale.pressSequentially('.25')
  await scale.press('Tab')
  await expect(scale).toHaveValue('0.25')
  await offset.click()
  await offset.press('ControlOrMeta+a')
  await offset.press('-')
  frame.status.latest.ain1.value=3.22
  stream.sendFrame(frame)
  await expect(reading).toContainText('3.220')
  await offset.pressSequentially('1.5')
  await offset.press('Tab')
  await expect(offset).toHaveValue('-1.5')
  await expect(axis).toContainText('AIN1')
  await expect(panel.locator('svg text', {hasText:/^1\.38$/})).toBeVisible()
  await panel.getByRole('button',{name:'恢复视图'}).click()
  await expect(scale).toHaveValue('1')
  await expect(offset).toHaveValue('0')
})

test('四路单选刻度、实虚线、独立比例颜色及显隐不影响读数',async({page},testInfo)=>{
  const errors:string[]=[];page.on('pageerror',error=>errors.push(error.message))
  await openChart(page)
  await page.getByRole('button',{name:'四路电压',exact:true}).click()
  const panel=page.locator('[data-mode="aux"]'),chart=panel.locator('.measurement-chart')
  await expect(panel.locator('input[type="checkbox"]')).toHaveCount(0)
  const middle=await chart.evaluate(el=>{const rect=el.querySelector('clipPath rect')!,zero=el.querySelector('.zero-line')!;return Number(zero.getAttribute('y1'))===Number(rect.getAttribute('y'))+Number(rect.getAttribute('height'))/2})
  expect(middle).toBe(true)
  await panel.getByRole('button',{name:'AIN2，选择Y轴刻度',exact:true}).click()
  await expect(panel.locator('.channel-select[aria-pressed="true"]')).toHaveCount(1)
  await expect(panel.locator('.axis-status')).toContainText('AIN2')
  await expect(panel.locator('path[data-channel="ain2"]')).not.toHaveAttribute('stroke-dasharray')
  await expect(panel.locator('path[data-channel="ain1"]')).toHaveAttribute('stroke-dasharray','6 4')
  const before=await panel.locator('path[data-channel="ain1"]').getAttribute('d')
  await panel.getByLabel('AIN2每格电压',{exact:true}).fill('0.25');await panel.getByLabel('AIN2每格电压',{exact:true}).press('Tab')
  expect(await panel.locator('path[data-channel="ain1"]').getAttribute('d')).toBe(before)
  await panel.getByLabel('AIN2曲线颜色',{exact:true}).fill('#dd3355')
  await expect(panel.locator('path[data-channel="ain2"]')).toHaveAttribute('stroke','#dd3355')
  await panel.getByRole('button',{name:'AIN2曲线显示开关',exact:true}).click()
  await expect(panel.locator('path[data-channel="ain2"]')).toBeHidden()
  await expect(panel.locator('.reading-number').nth(1)).toContainText('1.800')
  await panel.getByRole('button',{name:'AIN2，选择Y轴刻度',exact:true}).click()
  await expect(panel.locator('path[data-channel="ain2"]')).toBeHidden()
  await panel.getByRole('button',{name:'AIN2曲线显示开关',exact:true}).click()
  await panel.getByRole('button',{name:'恢复视图',exact:true}).click()
  const spacing=await panel.getByLabel('AIN1每格电压',{exact:true}).evaluate(el=>el.getBoundingClientRect().left-el.parentElement!.getBoundingClientRect().left)
  expect(spacing).toBeLessThanOrEqual(42)
  await expect(panel.locator('.channel-instructions,.chart-help,.waveform-hint')).toHaveCount(0)
  await page.screenshot({path:testInfo.outputPath('四路电压-正式界面.png'),fullPage:true})
  await page.setViewportSize({width:390,height:844})
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
  await page.screenshot({path:testInfo.outputPath('四路电压-窄屏.png'),fullPage:true})
  expect(errors).toEqual([])
})

test('历史超过原有短缓存后仍保留游标统计',async({page})=>{
  const stream=await openChart(page),panel=page.locator('[data-mode="battery"]')
  await panel.getByRole('switch',{name:'时间游标与统计'}).click()
  stream.send('chart-boot',240)
  await expect(panel.getByLabel('A游标时间')).toHaveValue('30.000')
  await expect(panel.locator('[data-stat="charge"]')).toHaveText('0.200000')
  await expect(panel.locator('.waveform-state')).toContainText('0:04:00')
})

test('补读时区分当前读数和历史，清空只接收本图点击以后的新样本',async({page})=>{
  const stream=await openChart(page)
  const battery=page.locator('[data-mode="battery"]'),aux=page.locator('[data-mode="aux"]')
  const state=battery.locator('.waveform-state')
  const frame=fixture('chart-boot',false,121)
  Object.assign(frame.status,{device_time_us:250e6,measurement_lag_ms:129000})
  frame.status.latest.battery_v={...frame.status.latest.battery_v,value:4.1,t_us:250e6}
  stream.sendFrame(frame)
  await expect(state).toContainText('正在补读')
  await expect(state).toContainText('129 秒')
  await expect(state).not.toContainText('实时')
  await expect(battery.locator('.reading-number').first()).toContainText('4.100')
  await battery.getByRole('button',{name:'清空',exact:true}).click()
  const next=fixture('chart-boot',false,122)
  Object.assign(next.status,{device_time_us:251e6,measurement_lag_ms:129000})
  stream.sendFrame(next)
  await expect(aux.locator('.waveform-state')).toHaveAttribute('data-count','4884')
  await expect(state).toHaveAttribute('data-count','0')
  const live=fixture('chart-boot',false,1).data.measurements.items.map((s,i)=>({...s,seq:15001+i,t_us:251e6+s.t_us}))
  Object.assign(next.data,{preview:{items:live,lost:0}})
  Object.assign(next.status,{device_time_us:252e6})
  stream.sendFrame(next)
  await expect(state).toHaveAttribute('data-count','22')
  await expect(battery.locator('svg.measurement-chart')).toHaveAttribute('data-window-start','251')
  await expect(aux.locator('.waveform-state')).toHaveAttribute('data-count','4884')
  Object.assign(next.data,{preview:{items:[],lost:0}})
  next.data.measurements.items=live.map(s=>({...s,cursor:s.seq}))
  Object.assign(next.status,{measurement_lag_ms:0})
  stream.sendFrame(next)
  await expect(aux.locator('.waveform-state')).toHaveAttribute('data-count','4928')
  await expect(state).toHaveAttribute('data-count','22')
  await expect(state).toContainText('实时')
  for(const row of Object.values(next.status.latest)) Object.assign(row,{stale:true,age_ms:3200})
  stream.sendFrame(next)
  await expect(state).toContainText('无新采样')
  await expect(battery.locator('.quality').first()).toHaveText('数据已过期')
  next.status.device_state_stale=true
  stream.sendFrame(next)
  await expect(state).toContainText('通信超时')
  next.status.connected=false
  stream.sendFrame(next)
  await expect(state).toContainText('已断开')
})

test('两组暂停、清空和导出独立，隐藏通道仍导出',async({page},testInfo)=>{
  const stream=await openChart(page),battery=page.locator('[data-mode="battery"]'),aux=page.locator('[data-mode="aux"]')
  await battery.getByRole('button',{name:'暂停显示'}).click()
  const count=await battery.locator('.waveform-state').getAttribute('data-count')
  stream.send('chart-boot',130)
  await expect(battery.locator('.waveform-state')).toHaveAttribute('data-count',count!)
  await expect(aux.locator('.waveform-state')).toHaveAttribute('data-count','5204')
  const downloadPromise=page.waitForEvent('download')
  await battery.getByRole('button',{name:'导出',exact:true}).click()
  const download=await downloadPromise
  const file=testInfo.outputPath('电池波形.csv');await download.saveAs(file)
  const {readFile}=await import('node:fs/promises'),csv=spreadsheetCsv(await readFile(file))
  expect(csv.startsWith('设备,启动')).toBe(true)
  expect(csv.trim().split('\n')).toHaveLength(2403)
  expect(csv).toContain('"battery_i","0.012","A"')
  expect(csv).not.toContain('"ain1"')
  await battery.getByRole('button',{name:'清空',exact:true}).click()
  await expect(battery.locator('.waveform-state')).toHaveAttribute('data-count','0')
  await expect(battery.getByRole('button',{name:'导出',exact:true})).toBeDisabled()
  await battery.getByRole('button',{name:'开始显示'}).click()
  stream.send('chart-boot',131)
  await expect(battery.locator('.waveform-state')).toHaveAttribute('data-count','20')
  await expect(battery.locator('svg.measurement-chart')).toHaveAttribute('data-window-start','130.1')
  await page.getByRole('button',{name:'四路电压',exact:true}).click()
  await aux.getByRole('button',{name:'AIN2曲线显示开关',exact:true}).click()
  const auxDownload=page.waitForEvent('download')
  await aux.getByRole('button',{name:'导出',exact:true}).click()
  const auxFile=testInfo.outputPath('四路电压波形.csv');await (await auxDownload).saveAs(auxFile)
  const auxCsv=spreadsheetCsv(await readFile(auxFile))
  expect(auxCsv.startsWith('设备,启动')).toBe(true)
  expect(auxCsv).toContain('"ain2","1.8","V"');expect(auxCsv).not.toContain('battery_')
  await aux.getByRole('button',{name:'清空',exact:true}).click()
  await expect(aux.locator('.waveform-state')).toHaveAttribute('data-count','0')
  await expect(battery.locator('.waveform-state')).toHaveAttribute('data-count','20')
})

test('桌面波形导出可识别中文编码且原始时间、数值和单位保持一致',async({page})=>{
  const exports:{filename:string;content:string}[]=[]
  await page.exposeFunction('captureWaveform',(args:{filename:string;content:string})=>{exports.push(args);return true})
  await page.addInitScript(()=>{
    // AI:只替换原生保存对话框，沿用实际图表、CSV生成和桌面调用链。
    (window as any).__TAURI__={core:{invoke:async(command:string,args:any)=>{
      if(command==='desktop_context') return {session_id:'chart-session',client_id:'chart-client',instance_id:'chart-runtime'}
      if(command==='desktop_save_waveform') return (window as any).captureWaveform(args)
      throw new Error(`未预期的桌面命令：${command}`)
    }}}
  })
  await openChart(page)
  for(const mode of ['battery','aux']) {
    if(mode==='aux') await page.getByRole('button',{name:'四路电压',exact:true}).click()
    await page.locator(`[data-mode="${mode}"]`).getByRole('button',{name:'导出',exact:true}).click()
    await expect.poll(()=>exports.length).toBe(mode==='battery'?1:2)
    const csv=spreadsheetCsv(Buffer.from(exports.at(-1)!.content,'utf8'))
    expect(csv.split('\r\n')[0]).toBe('设备,启动,采样时间_s,相对时间_s,通道,数值,单位,质量,前方断点')
    const rows=csv.trim().split('\r\n').slice(1).map(row=>row.slice(1,-1).split('","'))
    expect(rows).toHaveLength(1201*(mode==='battery'?2:4))
    expect(rows.every(row=>row.length===9)).toBe(true)
    expect(rows[0]).toEqual(['CHART-TEST','chart-boot','0.000000','0.000000',mode==='battery'?'battery_v':'ain1',mode==='battery'?'3.9':'3.3','V','uncalibrated','0'])
    expect(rows.at(-1)!.slice(2,7)).toEqual(['120.000000','120.000000',mode==='battery'?'battery_i':'ain4',mode==='battery'?'0.012':'0.003',mode==='battery'?'A':'V'])
  }
})

test('三小时以上的10Hz波形可交互并从原始采样计算电量',async({page},testInfo)=>{
  test.setTimeout(120000)
  const errors:string[]=[];page.on('pageerror',error=>errors.push(error.message))
  const stream=await openChart(page),frame=fixture('long-boot',false,0)
  const panel=page.locator('[data-mode="battery"]')
  // AI:批量注入3小时15分钟的真实格式数据，验证容量与交互，不冒充实板长时间运行。
  for(let part=0;part<13;part++) {
    const items:Sample[]=[]
    for(let tick=part*9000;tick<=(part+1)*9000;tick++) for(const [channel,value] of [['battery_v',3.9],['battery_i',.012]] as const) {
      items.push({channel,value,nominal:value,unit:channel==='battery_i'?'A':'V',quality:'uncalibrated',device_id:'CHART-TEST',boot_id:'long-boot',cursor:tick*2+(channel==='battery_v'?1:2),t_us:tick*100000})
    }
    frame.data.measurements.items=items
    frame.status.latest=Object.fromEntries(items.slice(-2).map(row=>[row.channel,row]))
    stream.sendFrame(frame)
    await expect(panel.locator('.waveform-state')).toHaveAttribute('data-count',String(((part+1)*9000+1)*2))
  }
  await expect(panel.locator('.waveform-state')).toContainText('3:15:00')
  await panel.getByRole('button',{name:'暂停显示'}).click()
  await panel.getByRole('switch',{name:'时间游标与统计'}).click()
  await panel.getByLabel('A游标时间').fill('0');await panel.getByLabel('A游标时间').press('Tab')
  await panel.getByLabel('B游标时间').fill('11700');await panel.getByLabel('B游标时间').press('Tab')
  await expect(panel.locator('[data-stat="charge"]')).toHaveText('39.000000')
  const size=await panel.locator('path[data-channel="battery_i"]').getAttribute('d')
  expect(size!.length).toBeLessThan(100000)
  await page.screenshot({path:testInfo.outputPath('三小时十五分钟波形.png'),fullPage:true})
  expect(errors).toEqual([])
})
