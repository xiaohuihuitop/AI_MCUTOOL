import { test, expect } from '@playwright/test'

test('中文跨块、显示暂停、换页及高速日志覆盖互不混淆', async ({page}) => {
  const chunks:string[] = []
  let sync = () => {}, reads = 0, oldest = 1
  await page.routeWebSocket('**/ws', ws => ws.onMessage(async () => {
    const status = await page.evaluate(async () => (await fetch('/api/runtime/status', {
      headers:{Authorization:'Bearer '+document.querySelector<HTMLMetaElement>('meta[name=mcutool-token]')!.content},
    })).json())
    status.device = {device_id:'TEST-SWD',boot_id:'first',hardware_revision:'A3.4',capabilities:['swd.configure','cmsis-dap.v2']}
    status.connection = {kind:'usb'}
    status.device_state_stale = false
    status.device_state = {device_id:'TEST-SWD',boot_id:'first',
      swd:{revision:1,target:'PY32F030x8',voltage_mv:3300,supply:false,ready:true,dap_active:true,can_enable:false}}
    status.connected = true
    status.instance_id = 'rtt'
    status.target = {request_id:'log',...status.device,stage:'listening',active:true,after:0,rtt:{channel:0,address:null},
      transport:'usb',target:'PY32F030x8',swd_revision:1,voltage_mv:3300,supply:false}
    sync = () => {
      status.target.next = chunks.length
      const data = {measurements:{items:[]},uart:{items:[]},events:{items:[]}}
      ws.send(JSON.stringify({status,data}))
    }
    sync()
  }))
  await page.route('**/api/data/rtt?*', route => {
    reads++
    const after = Number(new URL(route.request().url()).searchParams.get('after'))
    const start = Math.max(after, oldest-1)
    const items = chunks.slice(start,start+64).map((data_hex,i) => ({cursor:start+i+1,request_id:'log',data_hex}))
    return route.fulfill({json:{instance_id:'rtt',items,next:start+items.length,lost:start-after}})
  })
  await page.goto('/')
  const button = (name:string) => page.getByRole('button',{name,exact:true})
  await button('烧录与 RTT').click()
  const output = page.getByLabel('RTT 接收内容')
  const push = (data:string) => { chunks.push(data); sync() }
  await expect(page.getByRole('region',{name:'RTT 终端'})).toContainText('接收中')
  push('41e4b8')
  await expect(output).toHaveText('A')
  push('ade69687')
  await expect(output).toHaveText('A中文')
  await button('暂停显示').click()
  push('42')
  await expect(output).toHaveText('A中文')
  await button('继续显示').click()
  await expect(output).toHaveText('A中文B')
  await page.locator('.rtt-log').getByRole('button',{name:'HEX'}).click()
  await expect(output).toHaveText('41 E4 B8 AD E6 96 87 42')
  await button('UTF-8').click()
  const previous = reads
  await button('四路电压').click()
  for (let i=0;i<130;i++) chunks.push('61'.repeat(4096))
  oldest = 14
  sync()
  await expect(page.locator('.rtt-panel .badge')).toHaveText('接收中')
  expect(reads).toBe(previous)
  await button('烧录与 RTT').click()
  await expect(page.locator('.rtt-foot')).toContainText('覆盖 10 个数据块')
  await expect.poll(()=>output.evaluate(el=>el.textContent?.length)).toBe(65536)
  await expect(page.locator('.rtt-foot')).toContainText('64 KiB')
  expect(reads).toBe(previous+2)
  await button('清空日志').click()
  push('454e44')
  await expect(output).toHaveText('END')
})
