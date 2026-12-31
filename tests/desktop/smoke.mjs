import assert from 'node:assert/strict'
import { spawn, execFileSync } from 'node:child_process'
import { createServer } from 'node:net'
import { mkdirSync, openSync, readFileSync, writeFileSync, existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from '../../web/node_modules/playwright/index.mjs'

const root = fileURLToPath(new URL('../..', import.meta.url))
const desktopExe = process.env.MCUTOOL_TEST_DESKTOP
const serviceExe = process.env.MCUTOOL_TEST_SERVICE
const pwsh = process.env.MCUTOOL_TEST_PWSH
assert(desktopExe && serviceExe && pwsh, '显式指定桌面程序、后台程序和PowerShell 7')
// AI:单实例按登录会话共享，换安装路径和数据目录仍会把请求送到使用者的工作台。
const running = execFileSync(pwsh, ['-NoProfile','-Command',
  'Get-Process -Name mcutool-desktop -ErrorAction SilentlyContinue | Where-Object SessionId -eq (Get-Process -Id $PID).SessionId | Select-Object -ExpandProperty Id; exit 0'],
  {encoding:'utf8',windowsHide:true}).trim()
assert.ok(!running, '当前登录会话已有 MCU TOOL 工作台，请在独立 Windows 环境执行桌面测试。')
const runRoot = resolve(root, 'docs/temp', `desktop-ui-${Date.now()}`)
const dataDir = resolve(runRoot, 'runtime')
mkdirSync(runRoot, {recursive:true})
const python = resolve(root, '.venv/Scripts/python.exe')
const children = []
let browser, page, app, observer
const report = {status:'running', runRoot, desktopExe, checks:[]}

/** AI:分配互不重复的本机测试端口。@returns 三个暂未使用的端口。 */
async function ports() {
  const listeners = []
  for (let i=0;i<3;i++) {
    const server=createServer(); await new Promise(ok=>server.listen(0,'127.0.0.1',ok)); listeners.push(server)
  }
  const values=listeners.map(server=>server.address().port)
  await Promise.all(listeners.map(server=>new Promise(ok=>server.close(ok))))
  return values
}
const [fixturePort, runtimePort, debugPort] = await ports()
const endpoint=`http://127.0.0.1:${runtimePort}`
const appArgs=['--data-dir',dataDir,'--port',String(runtimePort),'--test-mode','--hidden']

/** AI:启动本测试自己的进程并记录其输出。@param name 日志名；exe 程序；args 参数；extra 附加启动选项。@returns 进程句柄。 */
function launch(name,exe,args,extra={}) {
  const log=openSync(resolve(runRoot,`${name}.log`),'a')
  const child=spawn(exe,args,{cwd:root,windowsHide:true,stdio:['ignore',log,log],...extra})
  children.push(child); return child
}

/** AI:有上限等待外部条件，失败保留具体检查名称。@param label 检查名；work 单次检查；timeout 上限。@returns 成功值。 */
async function until(label,work,timeout=45000) {
  const end=Date.now()+timeout
  while (Date.now()<end) {
    const value=await work()
    if (value) return value
    await new Promise(ok=>setTimeout(ok,100))
  }
  throw new Error(`超时：${label}`)
}

/** AI:查询当前测试后台，不创建观察会话。@returns 后台公开状态。 */
async function status() {
  const info=JSON.parse(readFileSync(resolve(dataDir,'runtime.json'),'utf8'))
  const response=await fetch(endpoint+'/api/runtime/status',{headers:{Authorization:'Bearer '+info.token}})
  assert.equal(response.status,200)
  return response.json()
}

/** AI:只针对当前测试桌面进程执行Windows窗口验证。@param action 操作；output 可选输出文件。@returns 验证输出。 */
function windowAction(action,output) {
  const result=execFileSync(pwsh,['-NoProfile','-ExecutionPolicy','Bypass','-File',resolve(root,'tests/desktop/window.ps1'),
    '-TargetProcessId',String(app.pid),'-ExpectedExe',desktopExe,'-Action',action,...(output?['-OutputPath',output]:[])],{encoding:'utf8',windowsHide:true,timeout:20000}).trim()
  if(action==='save') console.log(result)
  return result
}

/** AI:启动独立桌面进程并连接其专用WebView2调试端口。@returns 已显示工作台的页面。 */
async function openDesktop() {
  // AI:产品进程不借用开发环境；Python和Node仅由外部测试驱动使用。
  const desktopEnv={...process.env,PATH:resolve(process.env.SystemRoot,'System32')+';'+process.env.SystemRoot,
    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS:`--remote-debugging-address=127.0.0.1 --remote-debugging-port=${debugPort}`}
  delete desktopEnv.PYTHONPATH; delete desktopEnv.PYTHONHOME
  app=launch('desktop',desktopExe,appArgs,{env:desktopEnv})
  await until('WebView2调试端口',async()=>{try{return (await fetch(`http://127.0.0.1:${debugPort}/json/version`)).ok}catch{return false}})
  browser=await chromium.connectOverCDP(`http://127.0.0.1:${debugPort}`)
  page=await until('工作台页面',async()=>browser.contexts().flatMap(c=>c.pages())[0])
  await page.waitForURL(endpoint+'/',{timeout:45000})
  await page.getByText('测试环境 · 当前数据来自显式测试设备，不代表实物测量。',{exact:true}).waitFor()
  await until('桌面会话',async()=>(await status()).clients.some(c=>c.kind==='desktop'&&c.active))
}

/** AI:确认退出而不把网页关闭异常当成成功证据。@param command 明确退出命令。@returns 进程实际退出。 */
async function exitApp(command) {
  await page.evaluate(command=>window.__TAURI__.core.invoke(command),command).catch(()=>{})
  await until('桌面进程退出',async()=>app.exitCode!==null,15000)
  await browser.close().catch(()=>{})
}

try {
  launch('fixture',python,['-m','uvicorn','tests.device_server:app','--host','127.0.0.1','--port',String(fixturePort),'--log-level','warning'])
  await until('测试设备',async()=>{try{return (await fetch(`http://127.0.0.1:${fixturePort}/docs`)).ok}catch{return false}})
  launch('runtime',serviceExe,['serve','--data-dir',dataDir,'--port',String(runtimePort),'--test-mode'])
  await until('测试后台',async()=>{try{return (await fetch(endpoint)).ok}catch{return false}})
  await openDesktop()
  // AI:只在未连板时验证离线文件检查和 WebView2 的原生日志保存，不操作物理调试口。
  await page.getByRole('button',{name:'烧录与 RTT',exact:true}).click()
  await page.getByLabel('目标型号').selectOption('PY32F030x8')
  await page.getByRole('region',{name:'在线烧录'}).locator('input[type=file]').setInputFiles({name:'程序.bin',mimeType:'application/octet-stream',buffer:Buffer.from('0020002009000008fee70000','hex')})
  await page.getByText('文件检查通过',{exact:true}).waitFor()
  assert(await page.getByRole('button',{name:'开始烧录',exact:true}).isDisabled())
  assert.equal((await status()).connected,false)
  const rttFile=resolve(runRoot,'RTT日志.txt')
  await page.evaluate(()=>{window.savedRtt=window.__TAURI__.core.invoke('desktop_save_rtt',{filename:'MCUTOOL-RTT-test.txt',content:'测试日志\r\nCH 0\n'})})
  windowAction('save',rttFile)
  assert.equal(await page.evaluate(()=>window.savedRtt),true)
  assert.equal(readFileSync(rttFile,'utf8'),'测试日志\r\nCH 0\n')
  report.checks.push('烧录页未连板可检查程序，写入被禁用，RTT 日志经原生保存保持中文和换行')
  await page.getByRole('button',{name:'供电与测量',exact:true}).click()
  await page.getByRole('button',{name:'Wi-Fi',exact:true}).click()
  await page.getByLabel('设备地址',{exact:true}).fill(`http://127.0.0.1:${fixturePort}`)
  await page.getByLabel('访问令牌',{exact:true}).fill('fixture')
  await page.getByRole('button',{name:'连接工具',exact:true}).click()
  await page.getByRole('button',{name:'申请操作权',exact:true}).click()
  const keys=page.locator('.key-action-panel')
  const keyButton=name=>keys.getByRole('button',{name,exact:true})
  await keyButton('K3').hover()
  await page.mouse.down()
  await until('手动接通 K3',async()=>(await status()).device_state.keys_mask===4)
  await page.mouse.up()
  await until('松开 K3',async()=>(await status()).device_state.keys_mask===0)
  report.checks.push('手动按住 K3 后模拟设备接通，松开后断开')
  await keyButton('新建脚本').click()
  await page.getByLabel('脚本名称').fill('验收组合键')
  await keyButton('第 1 步 K2').click()
  await keyButton('第 3 步 K2').click()
  await page.getByLabel('第 2 步延迟').fill('1500')
  await page.getByLabel('持续循环',{exact:true}).check()
  await keyButton('保存脚本').click()
  await keyButton('导出按键脚本').click()
  await keyButton('确认导出').click()
  const scriptsFile=resolve(runRoot,'按键脚本.json')
  windowAction('save',scriptsFile)
  await until('按键脚本原生导出',()=>existsSync(scriptsFile))
  const exportedKeys=JSON.parse(readFileSync(scriptsFile,'utf8')).scripts
  assert.deepEqual(exportedKeys.map(s=>s.name),['验收组合键'])
  assert.deepEqual(exportedKeys[0].steps.map(s=>s.mask),[3,0,3])
  report.checks.push('原生另存为保存 JSON，组合键及名称回读正确')
  await keyButton('编辑 验收组合键').click()
  await keyButton('删除脚本').click()
  await keyButton('确认删除').click()
  const chooser=page.waitForEvent('filechooser')
  await keyButton('导入按键脚本').click()
  await (await chooser).setFiles(scriptsFile)
  await keyButton('确认导入').click()
  await keyButton('验收组合键 循环').click()
  await until('组合按键接通',async()=>(await status()).device_state.keys_mask===3)
  await keyButton('查看过程 验收组合键').click()
  await page.getByText('延迟 1500 毫秒',{exact:true}).waitFor()
  await page.screenshot({path:resolve(runRoot,'按键执行过程.png')})
  await keyButton('停止脚本').click()
  await keyButton('保存脚本').waitFor()
  await keyButton('取消').click()
  await until('停止循环后全部弹起',async()=>(await status()).device_state.keys_mask===0)
  report.checks.push('手动按放、组合脚本原生导出和导入、持续循环、过程查看与停止')
  const batteryPanel=page.locator('[data-mode="battery"]')
  await until('电池波形已到达',async()=>Number(await batteryPanel.locator('.waveform-state').getAttribute('data-count'))>2)
  const liveChart=batteryPanel.locator('svg.measurement-chart')
  await liveChart.evaluate(el=>{const r=el.getBoundingClientRect(),hit=el.querySelector('[data-drag="time"]');el.dispatchEvent(new WheelEvent('wheel',{bubbles:true,cancelable:true,clientX:r.left+r.width/2,clientY:r.top+Number(hit.getAttribute('y'))+30,deltaY:-300}))})
  const liveBefore=Number(await liveChart.getAttribute('data-window-end'))
  await until('缩放后的曲线继续推进',async()=>Number(await liveChart.getAttribute('data-window-end'))>liveBefore+.4)
  assert.equal(await batteryPanel.locator('.chart-help,.measurement-details,.waveform-hint').count(),0)
  report.checks.push('原生窗口缩放后最新时间继续推进，图表说明已移除')
  await batteryPanel.getByRole('button',{name:'暂停显示'}).click()
  const pausedCount=Number(await batteryPanel.locator('.waveform-state').getAttribute('data-count'))
  await batteryPanel.getByRole('button',{name:'导出',exact:true}).click()
  const waveformFile=resolve(runRoot,'电池波形.csv')
  windowAction('save',waveformFile)
  await until('电池波形原生导出',async()=>existsSync(waveformFile))
  const waveformCsv=readFileSync(waveformFile,'utf8')
  // AI:桌面 CSV 保留供中文 Excel 识别的 UTF-8 标记，随后才是列名。
  assert(waveformCsv.startsWith('\uFEFF设备,启动'))
  assert.equal(waveformCsv.trim().split('\n').length,pausedCount+1)
  assert(waveformCsv.includes('"battery_i"') && !waveformCsv.includes('"ain1"'))
  await batteryPanel.getByRole('button',{name:'开始显示'}).click()
  report.checks.push('独立电池波形暂停与原生CSV导出，行数及原始单位正确')
  await page.getByRole('button',{name:'真实电池',exact:true}).click()
  await page.getByRole('button',{name:'串口与记录',exact:true}).click()
  await page.getByRole('button',{name:'开始记录',exact:true}).click()
  await until('记录开始',async()=>(await status()).recording.state==='recording')
  const before=await status()
  assert.equal(before.control.owner.kind,'desktop')
  const blocked=await page.evaluate(async()=>{try{await window.__TAURI__.core.invoke('desktop_stop');return ''}catch(e){return String(e)}})
  assert.match(blocked,/记录/)
  report.checks.push('记录进行中拒绝停止后台')
  const cdp=await page.context().newCDPSession(page)
  windowAction('close')
  assert.equal(windowAction('visible'),'false')
  await cdp.send('Emulation.setScriptExecutionDisabled',{value:true})
  for (let i=0;i<5;i++) {
    await new Promise(ok=>setTimeout(ok,14000))
    const current=await status()
    assert.equal(current.recording.state,'recording')
    assert.equal(current.control.owner.id,before.control.owner.id)
    assert.equal(current.control.owner_active,true)
    assert(current.recording.written_records>before.recording.written_records)
    console.log(`隐藏与暂停页面脚本检查 ${i+1}/5：原生续约和记录正常`)
  }
  report.checks.push('关闭隐藏70秒且页面脚本暂停，操作权和磁盘记录保持')
  await cdp.send('Emulation.setScriptExecutionDisabled',{value:false})
  const second=launch('second-instance',desktopExe,appArgs)
  await until('重复启动退出第二进程',async()=>second.exitCode!==null,12000)
  assert.equal(windowAction('visible'),'true')
  assert.equal((await status()).instance_id,before.instance_id)
  report.checks.push('重复启动复用同一桌面窗口和后台')
  await page.reload()
  await until('重载后仍为原桌面会话',async()=>(await status()).control.owner_active)
  assert.equal((await status()).clients.filter(c=>c.kind==='desktop'&&c.active).length,1)
  report.checks.push('页面刷新复用原桌面会话')
  const observerLog=openSync(resolve(runRoot,'mcp-observer.log'),'a')
  observer=launch('observer',python,[resolve(root,'tests/desktop/mcp_observer.py'),serviceExe,dataDir],{stdio:['pipe','pipe',observerLog]})
  await new Promise((ok,bad)=>{observer.stdout.once('data',chunk=>{try{assert(JSON.parse(chunk.toString().trim()).ready);ok()}catch(e){bad(e)}});observer.once('exit',()=>bad(new Error('MCP观察者提前退出')))})
  await exitApp('desktop_exit')
  const continued=await status()
  assert(continued.connected && continued.recording.state==='recording')
  report.checks.push('退出桌面端后MCP与记录继续')
  await openDesktop()
  await page.getByRole('button',{name:'接管操作权',exact:true}).click()
  await page.getByRole('button',{name:'确认接管',exact:true}).click()
  await page.getByRole('button',{name:'串口与记录',exact:true}).click()
  await page.getByRole('button',{name:'停止并保存',exact:true}).click()
  await until('记录结束',async()=>(await status()).recording.state==='completed')
  await page.locator('.record-item').first().locator('summary').click()
  await page.getByRole('button',{name:'测量.jsonl',exact:true}).first().click()
  const measurement=resolve(runRoot,'测量.jsonl')
  windowAction('save',measurement)
  await until('原始记录保存',async()=>existsSync(measurement))
  assert(readFileSync(measurement,'utf8').trim().split('\n').length>0)
  JSON.parse(readFileSync(measurement,'utf8').trim().split('\n')[0])
  report.checks.push('原生保存对话框下载完整测量记录')
  const otherClient=await page.evaluate(async()=>{try{await window.__TAURI__.core.invoke('desktop_stop');return ''}catch(e){return String(e)}})
  assert.match(otherClient,/其他客户端/)
  report.checks.push('仍有MCP使用者时拒绝停止后台')
  await page.getByRole('button',{name:'设备设置',exact:true}).click()
  await page.getByText('后台与客户端',{exact:true}).click()
  await page.getByRole('button',{name:'导出诊断日志',exact:true}).click()
  const exported=resolve(runRoot,'desktop-diagnostics.zip')
  windowAction('save',exported)
  await until('原生对话框日志保存',async()=>existsSync(exported))
  execFileSync(python,['-c','import json,sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); assert set(z.namelist()) <= {"诊断信息.json","runtime.log","desktop.log"}; assert json.loads(z.read("诊断信息.json"))["version"] == "2.0.0"',exported],{windowsHide:true})
  report.checks.push('原生保存对话框导出诊断日志')
  await page.getByRole('button',{name:'供电与测量',exact:true}).click()
  const visible=launch('show-final-window',desktopExe,appArgs)
  await until('显示最终工作台',async()=>visible.exitCode!==null && windowAction('visible')==='true',12000)
  await page.screenshot({path:resolve(runRoot,'desktop-page.png'),fullPage:true})
  observer.stdin.write('detach\n')
  await until('MCP明确退出',async()=>observer.exitCode!==null,15000)
  await exitApp('desktop_stop')
  await until('后台实际停止',async()=>{try{await fetch(endpoint);return false}catch{return true}},15000)
  report.checks.push('停止后台并退出完成')
  report.status='passed'
} catch(error) {
  report.status='failed'; report.error=String(error.stack??error)
  if(page) { await page.screenshot({path:resolve(runRoot,'failure.png'),fullPage:true}).catch(()=>{}) }
  throw error
} finally {
  writeFileSync(resolve(runRoot,'result.json'),JSON.stringify(report,null,2),'utf8')
  for(const child of children.reverse()) {
    if(child.exitCode===null) {
      try { execFileSync('taskkill.exe',['/PID',String(child.pid),'/T','/F'],{windowsHide:true,stdio:'ignore'}) } catch {}
    }
  }
  console.log(`桌面验证结果：${runRoot}`)
}
