"""把随包看板做成一张自足页面，供控制台里 file:// 沙箱 iframe 离线加载。仅标准库，兼容系统 Python。

用法：python3 -I package-board.py 源 web 目录 目标 board 目录

网页版经由 /static/ 挂载提供脚本与样式。沙箱 iframe 的来源是 opaque，浏览器不允许它再读
file:// 兄弟文件，所以嵌入副本把样式与脚本整体内联、图片改成 data URI，不再请求任何资源。
转换后核对页面里没有 /static/ 也没有包外引用；源文件保持不变。
"""

import base64
import hashlib
import re
import sys
from pathlib import Path

MIME = {'.svg': 'image/svg+xml'}


def package(source, dest):
    source, dest = Path(source), Path(dest)
    try:
        dest.mkdir(parents=True)
    except OSError:
        raise SystemExit(f'目标目录已存在或无法创建：{dest}')

    scripts = []

    def read(name):
        if Path(name).name != name or (source / name).is_symlink():
            raise SystemExit('只允许使用看板目录内的资源')
        try:
            return (source / name).read_bytes()
        except OSError:
            raise SystemExit(f'缺少看板资源：{name}')

    def inline(name, tag):
        body = '\n' + read(name).decode('utf-8').replace('\r\n', '\n') + '\n'
        if f'</{tag}' in body.lower():
            raise SystemExit(f'{name} 含有 </{tag}>，不能内联')
        if tag == 'script':
            digest = base64.b64encode(hashlib.sha256(body.encode('utf-8')).digest()).decode('ascii')
            scripts.append(f"'sha256-{digest}'")
        return f'<{tag}>{body}</{tag}>'

    def data_uri(name):
        mime = MIME.get(Path(name).suffix)
        if not mime:
            raise SystemExit(f'不认识看板资源类型：{name}')
        return f'data:{mime};base64,' + base64.b64encode(read(name)).decode('ascii')

    html = (source / 'index.html').read_text(encoding='utf-8')
    html = re.sub(r'<link\s+rel="stylesheet"\s+href="/static/([^"]+)"\s*>',
                  lambda m: inline(m[1], 'style'), html)
    html = re.sub(r'<script\s+src="/static/([^"]+)"\s*>\s*</script>',
                  lambda m: inline(m[1], 'script'), html)
    html = re.sub(r'="/static/([^"]+)"', lambda m: '="' + data_uri(m[1]) + '"', html)
    outside = [ref for ref in re.findall(r'(?:src|href)="([^"]+)"', html) if not ref.startswith(('data:', '#'))]
    if '/static/' in html or outside:
        raise SystemExit(f'看板页面仍引用包外资源：{outside or "/static/"}')
    if not scripts or '<head>' not in html:
        raise SystemExit('看板入口缺少脚本或文档头')
    # 沙箱子页面不继承主窗口 CSP。只准执行这次打包的脚本，并阻止额外的网络连接。
    policy = ("default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; "
              "form-action 'none'; script-src " + ' '.join(scripts))
    meta = f'<meta http-equiv="Content-Security-Policy" content="{policy}">'
    (dest / 'index.html').write_text(html.replace('<head>', '<head>\n' + meta, 1), encoding='utf-8')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit('用法：package-board.py 源 web 目录 目标 board 目录')
    package(sys.argv[1], sys.argv[2])
