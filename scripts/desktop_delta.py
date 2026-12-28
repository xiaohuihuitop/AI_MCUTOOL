"""AI:从桌面实际构建产物生成运行文件清单和指定来源版本的增量安装器。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / 'integrations/desktop-files.json'
SERVICE = 'runtime/MCUTOOL-service/MCUTOOL-service.exe'
PENDING = SERVICE.removesuffix('.exe') + '.pending'
VERSION = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+')
RESOURCE = re.compile(r'^\s*File /a "/oname=([^"]+)" "([^"]+)"\s*$')


def digest(path):
    """AI:计算产物的完整内容摘要。@param path 文件路径。@return 小写 SHA256。"""
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def inventory():
    """AI:按安装后的相对路径记录运行文件。@return 版本及文件摘要，主程序每次升级都会替换。"""
    root = ROOT / 'desktop'
    version = json.loads((root / 'package.json').read_text(encoding='utf8'))['version']
    files = {p.relative_to(root).as_posix(): digest(p) for p in sorted((root / 'runtime/MCUTOOL-service').rglob('*')) if p.is_file()}
    if SERVICE not in files or not any(path.startswith('runtime/MCUTOOL-service/_internal/') for path in files):
        raise ValueError('请先生成完整后台程序')
    files['update-processes.ps1'] = digest(root / 'src-tauri/nsis/update-processes.ps1')
    return {'version': version, 'files': files}


def incremental_script(source, previous, current, output):
    """AI:从同次完整打包的 NSIS 脚本保留变化文件与原卸载规则。@param source 完整脚本。@param previous 已发布清单。@param current 新清单。@param output 输出文件名。@return 受版本约束的脚本及复用文件数量。"""
    base, target = previous['version'], current['version']
    if not VERSION.fullmatch(base) or not VERSION.fullmatch(target) or tuple(map(int, base.split('.'))) >= tuple(map(int, target.split('.'))):
        raise ValueError('增量包需要更低的正式来源版本')
    lines, seen, reused = [], set(), 0
    for line in source.splitlines():
        match = RESOURCE.fullmatch(line)
        if match:
            path, origin = match.groups()
            path = path.replace('\\', '/')
            if path == PENDING:
                path = SERVICE
            if path in seen or current['files'].get(path) != digest(Path(origin.replace('$$', '$'))):
                raise ValueError(f'完整安装器与文件清单不符：{path}')
            seen.add(path)
            # AI:后台入口在安装交接时会被移走，必须随新版本重新提供。
            if path != SERVICE and previous['files'].get(path) == current['files'][path]:
                reused += 1
                continue
        lines.append(line)
    if seen != set(current['files']) or not reused:
        raise ValueError('资源清单不完整或没有可复用文件')
    script = '\n'.join(lines) + '\n'
    # AI:双击或跨版本使用时必须在原安装交接开始前退出。
    guard = r'''
  ReadRegStr $R8 SHCTX "${UNINSTKEY}" "DisplayVersion"
  ${If} $UpdateMode != 1
  ${OrIf} $R8 != "@BASE@"
  ${OrIfNot} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
    MessageBox MB_OK|MB_ICONSTOP "此增量包仅供 MCU TOOL @BASE@ 在工作台内升级，请使用完整安装器。" /SD IDOK
    Abort
  ${EndIf}'''.replace('@BASE@', base)
    init = script.index('Function .onInit\n')
    end = script.index('\nFunctionEnd', init)
    script = script[:end] + guard + script[end:]
    if script.count(f'!define VERSION "{target}"') != 1:
        raise ValueError('NSIS 版本与清单不一致')
    for old, new in [
        ('!define OUTFILE "nsis-output.exe"', f'!define OUTFILE "{output}"'),
        ('!define INSTALLWEBVIEW2MODE "offlineInstaller"', '!define INSTALLWEBVIEW2MODE "skip"'),
    ]:
        if script.count(old) != 1:
            raise ValueError(f'不能识别此版本的 NSIS 模板：{old}')
        script = script.replace(old, new)
    return script, reused


def build(previous, release):
    """AI:编译增量安装器并记录原始文件摘要。@param previous 来源清单。@param release Tauri release 目录。@return 输出安装器位置。"""
    current = json.loads(INDEX.read_text(encoding='utf8'))
    nsis = release / 'nsis/x64'
    name = f"MCUTOOL-{current['version']}-from-{previous['version']}-windows-x64-delta.exe"
    script, reused = incremental_script((nsis / 'installer.nsi').read_text(encoding='utf-8-sig'), previous, current, name)
    # AI:与 Tauri 生成的完整安装器使用相同的 NSIS 工具和插件目录。
    compiler = Path(os.environ['LOCALAPPDATA']) / 'tauri/NSIS/makensis.exe'
    (nsis / 'delta.nsi').write_text(script, encoding='utf8', newline='\n')
    subprocess.run([str(compiler), '/INPUTCHARSET', 'UTF8', '/V2', 'delta.nsi'], cwd=nsis, check=True)
    output = release / 'bundle/nsis' / name
    (nsis / name).replace(output)
    print(f"复用 {reused} 个文件，更新 {len(current['files']) - reused} 个运行文件和桌面入口")
    print(f'{output.name}  {output.stat().st_size} bytes  {digest(output)}')
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from-version')
    parser.add_argument('--release', type=Path)
    args = parser.parse_args()
    if args.from_version:
        if not VERSION.fullmatch(args.from_version) or not args.release:
            parser.error('请指定来源版本号与完整构建目录')
        data = subprocess.check_output(['git', 'show', f'v{args.from_version}:integrations/desktop-files.json'], cwd=ROOT)
        old = json.loads(data)
        if old['version'] != args.from_version:
            parser.error('来源标签和文件清单版本不一致')
        build(old, args.release)
    else:
        INDEX.write_text(json.dumps(inventory(), ensure_ascii=False, indent=2) + '\n', encoding='utf8', newline='\n')
