import { test, expect } from '@playwright/test'

test('未接设备直接显示 A3.4 布局，所有电气状态均保持未知', async ({page},testInfo) => {
  await page.route('**/api/ports',r=>r.fulfill({json:{ports:[]}}))
  await page.goto('/')
  await page.getByRole('button',{name:'操作记录',exact:true}).click()
  const diagram=page.getByRole('region',{name:'工具板实时状态'})
  await expect(diagram).toContainText('布局预览')
  await expect(diagram.locator('.board-face image')).toHaveAttribute('href',/a34-front-.*\.png$/)
  await expect(diagram.locator('[data-swio]')).toHaveAttribute('data-swio','unknown')
  await expect(diagram.locator('[data-contact=unknown]')).toHaveCount(5)
  await expect(diagram.locator('[data-state=unknown]')).toHaveCount(4)
  await expect(diagram.locator('.swio-status')).not.toContainText(/已关闭|已开启|3.3 V|J19/)
  for (const width of [1280,920,390]) {
    await page.setViewportSize({width,height:900})
    expect(await diagram.evaluate(node=>node.scrollWidth<=node.clientWidth)).toBe(true)
    expect(await diagram.locator('.board-face').evaluate(node=>node.scrollWidth<=node.clientWidth)).toBe(true)
    await diagram.screenshot({path:testInfo.outputPath('离线板图-'+width+'.png')})
  }
})

test('操作记录的调试状态随真实回读变化，过期、错板或漏字段不亮绿灯', async ({page},testInfo) => {
  let send = (change:Record<string,unknown>={}, override:Record<string,unknown>={}) => {}
  const writes:string[]=[]
  page.on('request',r=>{if (r.url().includes('/api/commands')) writes.push(r.url())})
  await page.routeWebSocket('**/ws', ws=>ws.onMessage(async()=>{
    const original=await page.evaluate(async()=>(await fetch('/api/runtime/status',{
      headers:{Authorization:'Bearer '+document.querySelector<HTMLMetaElement>('meta[name=mcutool-token]')!.content}
    })).json())
    const id={device_id:'MCUTOOL-ABCDEF123456',boot_id:'a34-boot'}
    const target={...id, target:'PY32F030x8',voltage_mv:3300,supply:false,transport:'http',swd_revision:1,
      request_id:'capture-1',stage:'listening',active:true,received:12,rtt:{channel:0,address:null},hz:1000000,actor:'测试'}
    send=(change={},override={})=>{
      const swd={revision:1,target:target.target,voltage_mv:3300,supply:false,ready:true,dap_active:true,can_enable:false,...change}
      const status={...original,device:{...id,hardware_revision:'A3.4',capabilities:['swd.configure','swd.dap']},connected:true,
        connection:{kind:'http'},device_state_stale:false,device_state:{...id,swd,power:'battery',charge:true,keys_mask:21},target,...override}
      ws.send(JSON.stringify({status,data:{measurements:{items:[]},events:{items:[]},uart:{items:[]}}}))
    }
    send()
  }))
  await page.goto('/')
  const button=(name:string)=>page.getByRole('button',{name,exact:true})
  await button('操作记录').click()
  const diagram=page.getByRole('region',{name:'工具板实时状态'})
  const state=diagram.locator('.swio-status')
  await expect(diagram.locator('[data-contact=closed]')).toHaveCount(3)
  for (const n of [1,3,5]) await expect(diagram.locator('[data-key="'+n+'"]')).toHaveAttribute('data-contact','closed')
  await expect(diagram.locator('[data-route=battery]')).toHaveAttribute('data-state','on')
  await expect(diagram.locator('[data-route=charge]')).toHaveAttribute('data-state','on')
  await expect(diagram).toContainText('正在接收 RTT')
  await expect(state).toContainText('目标自供电')
  await expect(page.locator('.capture-row')).toContainText('接收中')
  await diagram.screenshot({path:testInfo.outputPath('按键与供电.png')})
  for (const [port,overrides] of [[{supply:undefined},{}],[{},{device_state_stale:true}],[{},{device_state:{boot_id:'old'}}]]) {
    send(port,overrides)
    await expect(state).toContainText('状态未更新',{timeout:1600})
    await expect(state).not.toContainText('已关闭')
    await expect(button('烧录与 RTT').locator('.online')).toHaveCount(0)
    await expect(page.locator('.capture-row')).toContainText('未更新')
    send()
    await expect(state).toContainText('已开启')
  }
  send({}, {target:{active:false,stage:'idle'}})
  await expect(diagram).toContainText('其他程序占用')
  send({dap_active:false},{target:{active:false,stage:'idle'}})
  await expect(diagram).toContainText('空闲')
  await button('烧录与 RTT').click()
  send({}, {device_state_stale:true})
  await expect(page.locator('.rtt-panel .badge')).toHaveText('状态未更新')
  await expect(page.locator('.target-config')).toContainText('状态未更新')
  expect(writes).toEqual([])
})
