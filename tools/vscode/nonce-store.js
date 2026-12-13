// 一次性票据：取出即作废，超时作废。
class NonceStore {
  constructor(ttlMs, now = Date.now) {
    this.ttlMs = ttlMs;
    this.now = now;
    this.entries = new Map();
  }

  put(key, value) {
    this.prune();
    this.entries.set(key, { value, expiresAt: this.now() + this.ttlMs });
  }

  // 存在且未过期时取出并删除，否则返回 undefined。
  take(key) {
    const entry = this.entries.get(key);
    this.entries.delete(key);
    this.prune();
    return entry && entry.expiresAt > this.now() ? entry.value : undefined;
  }

  prune() {
    const now = this.now();
    for (const [key, entry] of this.entries) {
      if (entry.expiresAt <= now) this.entries.delete(key);
    }
  }

  clear() {
    this.entries.clear();
  }
}

module.exports = { NonceStore };
