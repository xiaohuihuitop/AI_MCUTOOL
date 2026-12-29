import { test, expect } from '@playwright/test'

test('串口和事件按游标去重，清空后不重放，重启后只显示本次串口', async ({page}) => {
  let send = (boot: string, cursor: number) => {}
  await page.routeWebSocket('**/ws', ws => ws.onMessage(async () => {
    const snapshot = await page.evaluate(async () => (await fetch('/api/runtime/status', {
      headers:{Authorization:'Bearer '+document.querySelector<HTMLMetaElement>('meta[name=mcutool-token]')!.content},
    })).json())
    send = (boot, cursor) => {
      const device = {device_id:'TEST-A',boot_id:boot}
      const status = {...snapshot,connected:true,device}
      const events = {items:[{cursor,detail:'一条记录',received_at:1}]}
      const uart = {items:[{cursor:1,data_hex:'41',device_id:'TEST-A',boot_id:'first'},
                           ...(cursor>1?[{cursor,data_hex:'42',...device}]:[])]}
      ws.send(JSON.stringify({status,data:{measurements:{items:[],lost:0},events,uart}}))
    }
    send('first',1)
  }))
  await page.goto('/')
  await page.getByRole('button',{name:'串口与记录'}).click()
  const log = page.getByLabel('串口接收内容')
  await expect(log).toHaveText('A')
  send('first',1)
  send('first',2)
  await expect(log).toHaveText('AB',{timeout:2000})
  await page.getByRole('button',{name:'清空显示',exact:true}).click()
  send('first',2)
  send('first',3)
  await expect(log).toHaveText('B')
  send('second',4)
  await page.getByRole('button',{name:'操作记录',exact:true}).click()
  await expect(page.locator('.event-details summary')).toContainText('（4）')
  await page.getByRole('button',{name:'串口与记录'}).click()
  await expect(log).toHaveText('B')
})


test('推送停滞时冻结写入口，恢复推送后不重放操作', async ({page}) => {
  let send = () => {}
  let requests = 0
  await page.route('**/api/commands', route => {requests++;return route.abort()})
  await page.routeWebSocket('**/ws', ws => ws.onMessage(async () => {
    const snapshot = await page.evaluate(async () => (await fetch('/api/runtime/status', {
      headers:{Authorization:'Bearer '+document.querySelector<HTMLMetaElement>('meta[name=mcutool-token]')!.content},
    })).json())
    const client = snapshot.clients[snapshot.clients.length-1]
    const status = {...snapshot, connected:true, device_state_stale:false,
      control:{owner:client,owner_active:true,device_claimed:true}}
    send = () => ws.send(JSON.stringify({status,data:{measurements:{items:[]},events:{items:[]},uart:{items:[]}}}))
    send()
  }))
  await page.goto('/')
  const press = page.getByRole('button',{name:'K1',exact:true})
  await expect(press).toBeEnabled()
  await expect(press).toBeDisabled({timeout:5000})
  send()
  await expect(press).toBeEnabled()
  expect(requests).toBe(0)
})

test('两种连接都能开关 SWIO，供电改变与断流撤销旧确认', async ({page}) => {
  let send = (kind:string, supply:boolean, stale=false) => {}
  let writes = 0
  await page.route('**/api/commands', route=>{writes++;return route.abort()})
  await page.routeWebSocket('**/ws', ws => ws.onMessage(async () => {
    const snapshot = await page.evaluate(async () => (await fetch('/api/runtime/status', {
      headers:{Authorization:'Bearer '+document.querySelector<HTMLMetaElement>('meta[name=mcutool-token]')!.content},
    })).json())
    const client = snapshot.clients[snapshot.clients.length-1]
    send = (kind, supply, stale=false) => {
      const status = {...snapshot,connected:true,device_state_stale:stale,connection:{kind},
        device:{hardware_revision:'A3.4',device_id:'MCUTOOL-ABCDEF123456',boot_id:'demo',capabilities:['swd.configure','cmsis-dap.v2'],
          swd:{levels_mv:[1800,3300,5000],clocks_hz:[1000000],serial:'ABCDEF123456',vcc_supported:true}},
        control:{owner:client,owner_active:true,device_claimed:true},
        device_state:{device_id:'MCUTOOL-ABCDEF123456',boot_id:'demo',power:'off',charge:false,
          swd:{voltage_mv:3300,supply,target:'PY32F030x8',ready:true,dap_active:false,can_enable:false,revision:1}}}
      ws.send(JSON.stringify({status,data:{measurements:{items:[]},events:{items:[]},uart:{items:[]}}}))
    }
    send('http',false)
  }))
  await page.goto('/')
  const button = (name:string) => page.getByRole('button',{name,exact:true})
  await expect(button('断开连接')).toBeDisabled()
  await expect(button('释放操作权')).toBeDisabled()
  await expect(button('真实电池')).toBeDisabled()
  await button('烧录与 RTT').click()
  const toggle = page.getByRole('switch',{name:'SWIO 调试口'})
  const modal = page.getByRole('dialog')
  await expect(toggle).toBeVisible()
  send('http',false)
  await expect(toggle).toBeEnabled()
  await expect(button('开始接收')).toBeDisabled()
  await expect(page.locator('.target-workbench')).toContainText('未开放无线烧录和 RTT')
  await toggle.click()
  await expect(modal).toContainText('目标板保持自供电')
  send('http',true)
  await expect(modal).toHaveCount(0)
  await toggle.click()
  await expect(modal).toContainText('切断')
  send('http',true,true)
  await expect(modal).toHaveCount(0)
  await expect(toggle).toBeDisabled()
  await expect(button('烧录与 RTT').locator('.online')).toHaveCount(0)
  send('usb',true)
  await expect(toggle).toBeEnabled()
  await expect(button('断开连接')).toBeDisabled()
  await expect(button('释放操作权')).toBeDisabled()
  expect(writes).toBe(0)
})
