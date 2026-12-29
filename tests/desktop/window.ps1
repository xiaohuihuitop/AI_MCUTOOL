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
  [DllImport("user32.dll")] private static extern bool EnumChildWindows(IntPtr parent, Visitor visit, IntPtr arg);
  [DllImport("user32.dll")] private static extern int GetDlgCtrlID(IntPtr h);
  [DllImport("user32.dll")] private static extern bool IsWindowEnabled(IntPtr h);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] private static extern int GetClassName(IntPtr h, StringBuilder text, int count);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] private static extern IntPtr SendMessageTimeout(IntPtr h, uint message, IntPtr w, StringBuilder value, uint flags, uint timeout, out IntPtr result);
  /// AI:在本测试窗口寻找唯一的可操作控件。@param dialog 对话框。@param pid 进程。@param kind 窗口类。@param id 编号。@return 控件句柄或空。
  public static IntPtr Field(IntPtr dialog, int pid, string kind, int id) {
    var fields = new List<IntPtr>();
    EnumChildWindows(dialog, (h,a)=>{
      uint owner; GetWindowThreadProcessId(h,out owner);
      var text = new StringBuilder(128); GetClassName(h,text,128);
      if (owner == pid && text.ToString() == kind && GetDlgCtrlID(h) == id && IsWindowVisible(h) && IsWindowEnabled(h)) fields.Add(h);
      return true;
    },IntPtr.Zero);
    return fields.Count == 1 ? fields[0] : IntPtr.Zero;
  }
  /// AI:回读测试进程内的原生文件名框。@param edit 已核对句柄。@return 文件名或完整路径，失败时停止测试。
  public static string FileName(IntPtr edit) {
    IntPtr result;
    var text = new StringBuilder(32768);
    if (SendMessageTimeout(edit,0x000D,(IntPtr)text.Capacity,text,2,1500,out result)==IntPtr.Zero) throw new InvalidOperationException("无法读取保存文件名");
    return text.ToString();
  }
  /// AI:向指定工作台的文件名输入框逐字输入，使系统对话框收到编辑通知。@param handle 控件句柄。@param pid 测试程序编号。@param value 保存路径。@return 无。
  public static void TypeFileName(IntPtr edit, int pid, string value) {
    uint owner;
    GetWindowThreadProcessId(edit, out owner);
    if (owner != pid || edit == IntPtr.Zero) throw new InvalidOperationException("文件名控件不属于测试程序");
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
    # AI:部分 Windows 环境暂将原生输入框公开为 Pane。按测试进程、窗口类和编号共同确认，避免选到文件列表或地址栏。
    $handle = [IntPtr]$dialog.Current.NativeWindowHandle
    do {
        $filename = [DesktopTestWindow]::Field($handle, $TargetProcessId, 'Edit', 1001)
        $save = [DesktopTestWindow]::Field($handle, $TargetProcessId, 'Button', 1)
        if ($filename -ne [IntPtr]::Zero -and $save -ne [IntPtr]::Zero) { break }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $deadline)
    if ($filename -eq [IntPtr]::Zero -or $save -eq [IntPtr]::Zero) { throw '无法唯一识别本测试程序的保存控件' }
    # AI:文件名编辑框会异步更新保存目标，确认路径稳定后再点保存，保留回读证据。
    $initial = [DesktopTestWindow]::FileName($filename)
    [DesktopTestWindow]::TypeFileName($filename,$TargetProcessId,$OutputPath)
    Start-Sleep -Milliseconds 500
    $actual = [DesktopTestWindow]::FileName($filename)
    if ($actual -cne $OutputPath) { throw "保存路径未生效，读回 $actual" }
    Write-Output "保存文件 $initial -> $actual"
    if (-not [DesktopTestWindow]::PostMessage($save,0x00F5,[IntPtr]::Zero,[IntPtr]::Zero)) { throw '保存未提交' }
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
