"""AI:通过打包脚本的输入输出验证增量资源选择和来源限制。"""
import pytest

from scripts.desktop_delta import SERVICE, PENDING, digest, incremental_script


def test_only_updated_resources_are_copied(tmp_path):
    """AI:相同文件不重复打包，卸载清单保持原样，安装时限制来源。@param tmp_path 隔离资源目录。@return 无。"""
    files = {SERVICE:b'new', 'runtime/shared.dll':b'same', 'runtime/added':b'added', 'runtime/page.js':b'changed'}
    lines = ['!define OUTFILE "nsis-output.exe"', '!define INSTALLWEBVIEW2MODE "offlineInstaller"',
             '!define VERSION "2.0.1"', 'Function .onInit', 'FunctionEnd', 'Section Install', '  File "${MAINBINARYSRCPATH}"']
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        lines.append(f'  File /a "/oname={PENDING if name == SERVICE else name}" "{path}"')
    lines.extend(['SectionEnd', 'Section Uninstall', '  Delete "$INSTDIR\\runtime\\shared.dll"', 'SectionEnd'])
    source = '\n'.join(lines)
    previous = {'version':'2.0.0', 'files':{'runtime/shared.dll':digest(tmp_path / 'runtime/shared.dll'), 'runtime/page.js':'a'*64}}
    current = {'version':'2.0.1', 'files':{p:digest(tmp_path / p) for p in files}}
    delta, count = incremental_script(source, previous, current, 'update.exe')
    assert count == 1 and '"/oname=runtime/shared.dll"' not in delta
    assert 'Delete "$INSTDIR\\runtime\\shared.dll"' in delta and 'File "${MAINBINARYSRCPATH}"' in delta
    assert all(f'"/oname={path}"' in delta for path in [PENDING, 'runtime/added', 'runtime/page.js'])
    assert 'INSTALLWEBVIEW2MODE "skip"' in delta and '$R8 != "2.0.0"' in delta
    with pytest.raises(ValueError, match='来源版本'):
        incremental_script(source, current, current, 'update.exe')
    with pytest.raises(ValueError, match='清单不完整'):
        incremental_script(source.replace('File /a','File /r'), previous, current, 'update.exe')
    (tmp_path / 'runtime/shared.dll').write_bytes(b'tampered')
    with pytest.raises(ValueError, match='清单不符'):
        incremental_script(source, previous, current, 'update.exe')
