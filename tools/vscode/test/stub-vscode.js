// 与 VS Code 1.150.0 行为一致的 vscode 子集，只覆盖本扩展用到的 API。
// Uri.toString() 默认把 `=` 编码成 %3D，toString(true) 只编码 # 和 ?，与内置格式化函数一致。
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const PARTS = /^(([^:/?#]+?):)?(\/\/([^/?#]*))?([^?#]*)(\?([^#]*))?(#(.*))?/;
const ENCODED = {
  '#': '%23', '$': '%24', '&': '%26', '+': '%2B', ',': '%2C', '/': '%2F', ':': '%3A',
  ';': '%3B', '=': '%3D', '?': '%3F', '@': '%40', ' ': '%20',
};
const decode = (text) => text.replace(/(%[0-9A-Za-z]{2})+/g, (part) => decodeURIComponent(part));

function createUri({ scheme = '', authority = '', path = '', query = '', fragment = '' }) {
  return {
    scheme, authority, path, query, fragment,
    with(change) { return createUri({ scheme, authority, path, query, fragment, ...change }); },
    toString(skipEncoding) {
      const encode = (text, keep) => (skipEncoding
        ? text.replace(/[?#]/g, (c) => ENCODED[c])
        : text.replace(new RegExp(`[^a-z0-9._~${keep}-]`, 'g'), (c) => ENCODED[c] || encodeURIComponent(c)));
      let text = `${scheme}://${authority}${encode(path, '/')}`;
      if (query) text += `?${encode(query, '')}`;
      if (fragment) text += `#${encode(fragment, '')}`;
      return text;
    },
  };
}

// 读取标题或输入文字会让测试直接失败。
function createTerminal(pid, { processId } = {}) {
  return {
    processId: processId || Promise.resolve(pid),
    calls: [],
    show(preserveFocus) { this.calls.push(preserveFocus); },
    get name() { throw new Error('不能读取终端标题'); },
    sendText() { throw new Error('不能向终端输入'); },
  };
}

function createVscode({ remoteName, windowId = 1, asExternalUri } = {}) {
  const vscode = {
    Uri: {
      parse(text) {
        const m = PARTS.exec(text);
        return createUri({
          scheme: m[2] || '', authority: m[4] || '', path: decode(m[5] || ''),
          query: decode(m[7] || ''), fragment: decode(m[9] || ''),
        });
      },
    },
    env: {
      uriScheme: 'vscode',
      remoteName,
      asExternalUri: asExternalUri || ((uri) => Promise.resolve(uri.with({ query: `windowId=${windowId}` }))),
    },
    window: {
      terminals: [],
      registerUriHandler(handler) {
        vscode.handler = handler;
        return { dispose() {} };
      },
    },
  };
  return vscode;
}

// macOS 的套接字路径上限约 104 字节，os.tmpdir() 往往太长。
function tempBase() {
  const base = ['/tmp', os.tmpdir()].filter((dir) => fs.existsSync(dir)).sort((a, b) => a.length - b.length)[0];
  return fs.mkdtempSync(path.join(base, 'inkfinch-'));
}

module.exports = { createUri, createTerminal, createVscode, tempBase };
