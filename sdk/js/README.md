# JavaScript 客户端

单文件，零依赖，Node 18+（用内置 `fetch`）。把 `pcbridge.js` 拷进项目就能用。

## 两种用法

```js
const { PCBridge, PCBridgeError } = require('./pcbridge');

// 1) 走登记表，自动按候选链回退
const pc = new PCBridge({ device: 'home-pc', registry: 'http://1.2.3.4:8770' });

// 2) 直连，已经知道地址
const pc2 = new PCBridge({ base: 'http://100.73.99.22:8765' });

const info = await pc.info();
console.log(info.addresses);
```

## 接口

| 方法 | 说明 |
| --- | --- |
| `candidates()` | 按优先级返回可用 base URL |
| `health(timeout?)` | 存活探测，默认超时 15 秒 |
| `info()` | 设备信息与地址列表 |
| `screenshot()` | 截屏，返回 base64 |
| `exec(cmd, timeout?)` | 执行命令 |
| `ls(path=".")` | 列目录 |
| `read(path)` | 读文件 |
| `write(path, content)` | 写文件 |

已经知道地址就先用 `base`，省掉一次登记表往返。

## 令牌

顺序固定：构造参数 > 环境变量 > 令牌文件。

- `deviceToken` → `PCBRIDGE_TOKEN` → `~/.pcbridge-token`
- `registryToken` → `PCBRIDGE_REGISTRY_TOKEN` → `~/.pcbridge-registry-token`

Windows 上 `~` 走 `os.homedir()`，就是 `%USERPROFILE%`。

## 错误

`PCBridgeError.status` 为 `null` 表示没拿到 HTTP 响应（连不上、超时）；有值就是 HTTP 状态码，`body` 里是服务端返回的 JSON。

`request()` 遇到连接类错误会换下一个候选，遇到 HTTP 错误直接抛，不会拿 401 去试下一台。

## 超时

默认 8 秒。`health()` 单独给到 15 秒，因为 PowerShell 版 agent 冷启动第一个请求可能占十几秒。

```js
await pc.health();        // 15 秒
await pc.health(3000);    // 自己定
```
