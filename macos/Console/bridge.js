/*
 * 墨雀控制台 — 原生桥接封装（仅通过已批准的 inkfinch message handler）。
 * 不发起网络请求，不执行命令，不接受任意动作、路径或地址。
 */
(function (global) {
  'use strict';

  const NS = global.InkFinchConsole = global.InkFinchConsole || {};
  const GENERIC_ERROR = '操作没有完成，请稍后重试。';
  const MISSING_BRIDGE = '未连接到墨雀应用，请从墨雀窗口打开本页面。';

  function safeMessage(error) {
    let text = '';
    if (typeof error === 'string') text = error;
    else if (error && typeof error.message === 'string') text = error.message;
    text = text.trim();
    if (!text) return GENERIC_ERROR;
    return text.length > 300 ? text.slice(0, 300) + '…' : text;
  }

  function post(payload) {
    return new Promise(function (resolve, reject) {
      const handlers = global.webkit && global.webkit.messageHandlers;
      const inkfinch = handlers && handlers.inkfinch;
      if (!inkfinch || typeof inkfinch.postMessage !== 'function') {
        reject(new Error(MISSING_BRIDGE));
        return;
      }
      let result;
      try {
        result = inkfinch.postMessage(payload);
      } catch (error) {
        reject(new Error(safeMessage(error)));
        return;
      }
      if (!result || typeof result.then !== 'function') {
        reject(new Error(GENERIC_ERROR));
        return;
      }
      result.then(
        function (value) { resolve(value); },
        function (error) { reject(new Error(safeMessage(error))); }
      );
    });
  }

  function textValue(value, label) {
    if (typeof value !== 'string' || !value || value.length > 160) {
      throw new Error(label + '标识无效。');
    }
    return value;
  }

  const bridge = {
    snapshot: function () {
      return post({ action: 'snapshot' });
    },

    board: function () {
      return post({ action: 'board' });
    },

    logs: function () {
      return post({ action: 'logs' });
    },

    integration: function (id) {
      return post({ action: 'integration', value: textValue(id, '集成'), confirm: true });
    },

    pair: function () {
      return post({ action: 'pair', confirm: true });
    },

    cancelPair: function () {
      return post({ action: 'cancelPair', confirm: true });
    },

    revoke: function (deviceId) {
      return post({ action: 'revoke', value: textValue(deviceId, '设备'), confirm: true });
    },

    provider: function (provider) {
      if (provider !== 'qwen' && provider !== 'deepseek') {
        throw new Error('不支持的语音识别方式。');
      }
      return post({ action: 'provider', value: provider, confirm: true });
    },

    installModel: function () {
      return post({ action: 'installModel', confirm: true });
    },

    poll: function (seconds) {
      const value = Number(seconds);
      if (!Number.isInteger(value) || value < 5 || value > 120) {
        throw new Error('轮询间隔必须是 5 到 120 之间的整数。');
      }
      return post({ action: 'poll', value: value, confirm: true });
    },

    install: function () {
      return post({ action: 'install', confirm: true });
    },

    start: function () {
      return post({ action: 'start', confirm: true });
    },

    stop: function () {
      return post({ action: 'stop', confirm: true });
    },

    restart: function () {
      return post({ action: 'restart', confirm: true });
    },

    login: function (enabled) {
      if (typeof enabled !== 'boolean') throw new Error('登录项设置无效。');
      return post({ action: 'login', value: enabled, confirm: true });
    },

    notifications: function () {
      return post({ action: 'notifications' });
    }
  };

  NS.bridge = Object.freeze(bridge);
})(typeof window !== 'undefined' ? window : globalThis);
