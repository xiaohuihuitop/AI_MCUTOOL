param(
    [Parameter(Mandatory=$true)][int]$TargetProcessId,
    [Parameter(Mandatory=$true)][string]$ExpectedExe,
    [Parameter(Mandatory=$true)][ValidateSet('visible','close','save','inspect')][string]$Action,
    [string]$OutputPath
)
# AI:只操作验证脚本创建的明确程序，输出文件限制在本项目docs/temp内。
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$projectRoot = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$targetProcess = Get-Process -Id $TargetProcessId
if ([System.IO.Path]::GetFullPath($targetProcess.Path) -ne [System.IO.Path]::GetFullPath($ExpectedExe)) { throw '目标进程与测试程序不一致' }
if ($OutputPath) {
    $OutputPath = [System.IO.Path]::GetFullPath($OutputPath)
    $allowedRoot = [System.IO.Path]::GetFullPath((Join-Path $projectRoot 'docs/temp')) + '\'
    if (-not $OutputPath.StartsWith($allowedRoot,[System.StringComparison]::OrdinalIgnoreCase)) { throw '验证输出必须位于docs/temp' }
}
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
Add-Type @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class DesktopTestWindow {
  private delegate bool Visitor(IntPtr h, IntPtr arg);
  [DllImport("user32.dll")] private static extern bool EnumWindows(Visitor visit, IntPtr arg);
  [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] private static extern int GetWindowText(IntPtr h, StringBuilder text, int count);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint message, IntPtr w, IntPtr l);
  [DllImport("user32.dll",CharSet=CharSet.Unicode)] private static extern IntPtr SendMessage(IntPtr h, uint message, IntPtr w, IntPtr l);
  /// AI:向指定工作台的文件名输入框逐字输入，使系统对话框收到编辑通知。@param handle 控件句柄。@param pid 测试程序编号。@param value 保存路径。@return 无。
  public static void TypeFileName(int handle, int pid, string value) {
    IntPtr edit = new IntPtr(handle);
    uint owner;
    GetWindowThreadProcessId(edit, out owner);
    if (owner != pid || handle == 0) throw new InvalidOperationException("文件名控件不属于测试程序");
    SendMessage(edit, 0x00B1, IntPtr.Zero, new IntPtr(-1)); // AI:EM_SETSEL 全选文件名。
    foreach (char ch in value) SendMessage(edit, 0x0102, new IntPtr(ch), new IntPtr(1)); // AI:WM_CHAR 输入路径。
  }
  /// AI:枚举指定PID的工作台顶层窗口。@param pid 明确测试进程。@return 匹配的窗口句柄。
  public static IntPtr[] Find(int pid) {
    var windows = new List<IntPtr>();
    EnumWindows((h,a)=>{uint owner; GetWindowThreadProcessId(h,out owner); var title=new StringBuilder(256); GetWindowText(h,title,256); if(owner==pid && title.ToString().StartsWith("MCU TOOL"))windows.Add(h); return true;},IntPtr.Zero);
    return windows.ToArray();
  }
}
'@
$windows = [DesktopTestWindow]::Find($TargetProcessId)
if ($Action -eq 'save' -or $Action -eq 'inspect') {
    $condition = [System.Windows.Automation.AndCondition]::new(
        [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ProcessIdProperty,$TargetProcessId),
        [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ClassNameProperty,'#32770'))
    $deadline = [DateTime]::UtcNow.AddSeconds(12)
    do {
        $dialog = [System.Windows.Automation.AutomationElement]::RootElement.FindFirst([System.Windows.Automation.TreeScope]::Children,$condition)
        if (-not $dialog) { Start-Sleep -Milliseconds 100 }
    } while (-not $dialog -and [DateTime]::UtcNow -lt $deadline)
    if (-not $dialog) { throw '未找到本测试程序的保存对话框' }
    if ($Action -eq 'inspect') {
        $dialog.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition) | ForEach-Object {
            [PSCustomObject]@{name=$_.Current.Name;id=$_.Current.AutomationId;type=$_.Current.ControlType.ProgrammaticName}
        } | ConvertTo-Json
        exit 0
    }
    # AI:列表项目也可能使用相同AutomationId，必须同时核对控件类型。
    $filename = $dialog.FindFirst([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.AndCondition]::new(
        [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::AutomationIdProperty,'1001'),
        [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty,[System.Windows.Automation.ControlType]::Edit)))
    $save = $dialog.FindFirst([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.AndCondition]::new(
        [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::AutomationIdProperty,'1'),
        [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty,[System.Windows.Automation.ControlType]::Button)))
    if (-not $filename -or -not $save) { throw '保存对话框控件不匹配，请检查实际UI自动化树' }
    # AI:文件名编辑框会异步更新保存目标，确认路径稳定后再点保存，保留回读证据。
    $value = [System.Windows.Automation.ValuePattern]$filename.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
    $initial = $value.Current.Value
    $filename.SetFocus()
    [DesktopTestWindow]::TypeFileName($filename.Current.NativeWindowHandle,$TargetProcessId,$OutputPath)
    Start-Sleep -Milliseconds 500
    $actual = $value.Current.Value
    if ($actual -cne $OutputPath) { throw "保存路径未生效，读回 $actual" }
    Write-Output "保存文件 $initial -> $actual"
    ([System.Windows.Automation.InvokePattern]$save.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)).Invoke()
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    while (-not (Test-Path -LiteralPath $OutputPath -PathType Leaf) -and [DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 100
    }
    if (-not (Test-Path -LiteralPath $OutputPath -PathType Leaf)) {
        $files = Get-ChildItem -LiteralPath (Split-Path -Parent $OutputPath) -File | Select-Object -ExpandProperty Name
        $locations = @([Environment]::GetFolderPath('MyDocuments'),[Environment]::GetFolderPath('DesktopDirectory'),(Join-Path $env:USERPROFILE 'Downloads'),$projectRoot)
        $found = Get-ChildItem -LiteralPath $locations -File -ErrorAction SilentlyContinue | Where-Object Name -Like "$initial*" | Select-Object -ExpandProperty FullName
        throw "未在指定位置保存 $actual，测试目录内有 $files，其他位置同名文件 $found"
    }
    exit 0
}
if ($windows.Count -ne 1) { throw '未唯一识别测试工作台窗口' }
$window = $windows[0]
switch ($Action) {
    'visible' { [DesktopTestWindow]::IsWindowVisible($window).ToString().ToLowerInvariant() }
    'close' { [DesktopTestWindow]::PostMessage($window,0x0010,[IntPtr]::Zero,[IntPtr]::Zero) | Out-Null; 'close-requested' }
}
