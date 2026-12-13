// 扩展入口：把真正的 vscode 命名空间接到 terminal-focus。必须在加载时就导出 activate/deactivate。
let focus = null;

module.exports = {
  activate(context) {
    focus = require('./terminal-focus').createTerminalFocus(require('vscode'));
    focus.activate(context);
  },
  deactivate() {
    if (focus) focus.deactivate();
    focus = null;
  },
};
