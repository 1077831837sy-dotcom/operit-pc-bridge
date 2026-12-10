'use strict';

// operit-pc-bridge JavaScript 客户端。零依赖，Node 18+（用内置 fetch）。
// 两种建法：
//   new PCBridge({ device: 'home-pc', registry: 'http://1.2.3.4:8770' })  // 走登记表 + 候选链回退
//   new PCBridge({ base: 'http://100.73.99.22:8765' })                    // 直连

const fs = require('fs');
const os = require('os');
const path = require('path');

const DEFAULT_TIMEOUT = 8000;
const HEALTH_TIMEOUT = 15000;

class PCBridgeError extends Error {
  constructor(message, status = null, body = null) {
    super(message);
    this.name = 'PCBridgeError';
    this.status = status;
    this.body = body;
  }
}

function readTokenFile(p) {
  try {
    return fs.readFileSync(p, 'utf8').trim();
  } catch (e) {
    return '';
  }
}

function trimSlash(u) {
  return u ? String(u).replace(/\/+$/, '') : u;
}

class PCBridge {
  constructor(opts = {}) {
    const {
      base = null,
      device = null,
      registry = null,
      deviceToken = null,
      registryToken = null,
      deviceTokenFile = null,
      registryTokenFile = null,
      timeout = DEFAULT_TIMEOUT,
      fetch: customFetch = null,
    } = opts;

    if (!base && !(device && registry)) {
      throw new Error('要么给 base，要么给 device + registry');
    }

    this.base = trimSlash(base);
    this.device = device;
    this.registry = trimSlash(registry);
    this.timeout = timeout;
    this._deviceToken = deviceToken;
    this._registryToken = registryToken;
    this._deviceTokenFile = deviceTokenFile;
    this._registryTokenFile = registryTokenFile;
    this._fetch = customFetch || globalThis.fetch;
    if (typeof this._fetch !== 'function') {
      throw new Error('需要 Node 18+ 的全局 fetch，或在 opts.fetch 里传一个');
    }
  }

  // ---------- 令牌：参数 > 环境变量 > 令牌文件 ----------
  deviceToken() {
    if (this._deviceToken) return this._deviceToken;
    if (process.env.PCBRIDGE_TOKEN) return process.env.PCBRIDGE_TOKEN.trim();
    const p = this._deviceTokenFile
      || process.env.PCBRIDGE_TOKEN_FILE
      || path.join(os.homedir(), '.pcbridge-token');
    return readTokenFile(p);
  }

  registryToken() {
    if (this._registryToken) return this._registryToken;
    if (process.env.PCBRIDGE_REGISTRY_TOKEN) return process.env.PCBRIDGE_REGISTRY_TOKEN.trim();
    const p = this._registryTokenFile
      || process.env.PCBRIDGE_REGISTRY_TOKEN_FILE
      || path.join(os.homedir(), '.pcbridge-registry-token');
    return readTokenFile(p);
  }

  // ---------- 底层请求 ----------
  async _http(method, url, body, headers = {}, timeout = null) {
    const ms = timeout || this.timeout;
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), ms);
    const opts = {
      method,
      headers: Object.assign({ 'Content-Type': 'application/json' }, headers),
      signal: ctl.signal,
    };
    if (body !== undefined) opts.body = JSON.stringify(body);

    let res;
    try {
      res = await this._fetch(url, opts);
    } catch (e) {
      const why = e && e.name === 'AbortError' ? `timeout after ${ms}ms` : (e && e.message ? e.message : String(e));
      throw new PCBridgeError(`${method} ${url} -> ${why}`);
    } finally {
      clearTimeout(timer);
    }

    const text = await res.text();
    let payload = {};
    if (text) {
      try {
        payload = JSON.parse(text);
      } catch (e) {
        payload = { raw: text };
      }
    }
    if (!res.ok) {
      throw new PCBridgeError(`HTTP ${res.status}: ${JSON.stringify(payload)}`, res.status, payload);
    }
    return payload;
  }

  // ---------- 候选链 ----------
  async candidates() {
    if (this.base) return [this.base];
    const data = await this._http(
      'GET',
      `${this.registry}/resolve/${encodeURIComponent(this.device)}`,
      undefined,
      { 'X-Registry-Token': this.registryToken() },
    );
    const urls = (data.candidates || []).map((c) => c && c.url).filter(Boolean);
    if (!urls.length) {
      throw new PCBridgeError(`登记表里没有可用候选: ${JSON.stringify(data)}`, 404, data);
    }
    return urls;
  }

  // 连接类错误换下一个候选，拿到 HTTP 响应就直接抛
  async request(method, p, body) {
    const errors = [];
    for (const base of await this.candidates()) {
      try {
        return await this._http(method, base + p, body, {
          'X-Device-Token': this.deviceToken(),
        });
      } catch (e) {
        if (e.status !== null && e.status !== undefined) throw e;
        errors.push(`${base} -> ${e.message}`);
      }
    }
    throw new PCBridgeError(`所有候选都不通: ${errors.join('; ')}`);
  }

  // ---------- 接口 ----------
  async health(timeout = HEALTH_TIMEOUT) {
    const base = this.base || (await this.candidates())[0];
    return this._http('GET', `${base}/health`, undefined, {}, timeout);
  }

  info() {
    return this.request('GET', '/info');
  }

  screenshot() {
    return this.request('GET', '/screenshot');
  }

  exec(cmd, timeout = null) {
    const body = { cmd };
    if (timeout) body.timeout = timeout;
    return this.request('POST', '/exec', body);
  }

  ls(dir = '.') {
    return this.request('GET', `/ls?path=${encodeURIComponent(dir)}`);
  }

  read(file) {
    return this.request('POST', '/read', { path: file });
  }

  write(file, content) {
    return this.request('POST', '/write', { path: file, content });
  }
}

module.exports = { PCBridge, PCBridgeError, DEFAULT_TIMEOUT, HEALTH_TIMEOUT };
