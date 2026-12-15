"""用标准库打包本地 VS Code 扩展，不请求 Marketplace 或安装 npm 依赖。"""

import argparse
import json
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'tools' / 'vscode'


def main():
    package = json.loads((SRC / 'package.json').read_text(encoding='utf-8'))
    identity = f"{package['publisher']}.{package['name']}"
    if identity != 'inkfinch.terminal-focus':
        raise ValueError('扩展标识与通知回调不匹配')
    parser = argparse.ArgumentParser()
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'build')
    folder = parser.parse_args().output_dir
    output = folder / f"{identity}-{package['version']}.vsix"
    output.parent.mkdir(parents=True, exist_ok=True)
    manifest = f'''<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
  <Metadata>
    <Identity Language="en-US" Id={quoteattr(package['name'])} Version={quoteattr(package['version'])} Publisher={quoteattr(package['publisher'])}/>
    <DisplayName>{escape(package.get('displayName', identity))}</DisplayName>
    <Description>{escape(package.get('description', ''))}</Description>
    <Properties><Property Id="Microsoft.VisualStudio.Code.Engine" Value={quoteattr(package['engines']['vscode'])}/></Properties>
  </Metadata>
  <Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/></Installation>
  <Dependencies/>
  <Assets><Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/></Assets>
</PackageManifest>'''
    types = '''<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="json" ContentType="application/json"/>
  <Default Extension="js" ContentType="application/javascript"/>
  <Default Extension="vsixmanifest" ContentType="text/xml"/>
</Types>'''
    # 作为安装清单的一部分，压缩包不应随构建时间或文件时间戳变化。
    with ZipFile(output, 'w') as package_file:
        def add(name, data):
            package_file.writestr(ZipInfo(name), data)
        add('extension.vsixmanifest', manifest)
        add('[Content_Types].xml', types)
        for module in [SRC / 'package.json', *sorted(SRC.glob('*.js'))]:
            add('extension/' + module.name, module.read_bytes())
    print(output)


if __name__ == '__main__':
    main()
