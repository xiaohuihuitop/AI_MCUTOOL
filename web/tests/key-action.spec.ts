import { test, expect } from '@playwright/test'

test('按键动作模板可编辑，有限序列和持续循环使用对应任务', async ({ page }) => {
  const commands: Record<string, any>[] = []
  page.on('request', request => {
    if (request.url().endsWith('/api/commands') && request.method() === 'POST') {
      commands.push(request.postDataJSON())
    }
  })
  await page.goto('/')
  await expect(page.getByText('测试环境 · 当前数据来自显式测试设备，不代表实物测量。')).toBeVisible()
  await page.getByRole('button', {name:'Wi-Fi', exact:true}).click()
  await page.getByLabel('设备地址', {exact:true}).fill('http://127.0.0.1:28767')
  await page.getByLabel('访问令牌', {exact:true}).fill('fixture')
  await page.getByRole('button', {name:'连接工具', exact:true}).click()
  await page.getByRole('button', {name:'申请操作权', exact:true}).click()

  const panel = page.locator('.key-action-panel')
  await panel.getByLabel('按键动作模板', {exact:true}).selectOption('hold-double')
  await expect(panel.locator('.key-action-step')).toHaveCount(6)
  await panel.getByLabel('按下 / ms', {exact:true}).fill('50')
  await panel.getByLabel('执行次数', {exact:true}).fill('2')
  await panel.getByRole('button', {name:'执行按键', exact:true}).click()
  await expect.poll(() => commands.filter(command => command.method === 'keys.run').length).toBe(1)
  const finite = commands.find(command => command.method === 'keys.run')!
  expect(finite.params.repeat).toBe(2)
  expect(finite.params.steps).toHaveLength(6)
  await expect(page.locator('.notice')).toContainText('按键操作：已完成')

  await panel.getByLabel('持续循环', {exact:true}).check()
  await panel.getByRole('button', {name:'开始循环', exact:true}).click()
  await expect.poll(() => commands.filter(command => command.method === 'keys.loop').length).toBe(1)
  await expect(panel.locator('.badge')).toContainText('持续执行', {timeout: 10000})
  await expect(panel.getByRole('button', {name:'取消', exact:true})).toBeEnabled()
  await panel.getByRole('button', {name:'取消', exact:true}).click()
  await expect(page.locator('.notice')).toContainText('取消按键')
  await expect(panel.locator('.key-cap.pressed')).toHaveCount(0)
})
