const { spawn } = require('node:child_process')
const { randomBytes } = require('node:crypto')
const { once } = require('node:events')
const path = require('node:path')
const readline = require('node:readline')
const { setTimeout: delay } = require('node:timers/promises')

class LocalBackend {
  constructor(root, onExit, profileDirectory) {
    this.root = root
    this.onExit = onExit
    this.profileDirectory = profileDirectory
  }

  async start() {
    if (this.starting) return this.starting
    if (this.base) return
    this.starting = this.launch()
    try {
      await this.starting
    } finally {
      this.starting = null
    }
  }

  async launch() {
    const python = path.join(this.root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
    const token = randomBytes(32).toString('base64url')
    const child = spawn(python, ['-u', path.join(this.root, 'backend', 'serve.py')], {
      cwd: this.root, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'],
      env: { ...process.env, ZHISWAY_DESKTOP_PROFILE_DIR: this.profileDirectory },
    })
    this.child = child
    child.stdin.on('error', () => {})
    child.on('error', () => {})
    child.once('exit', () => {
      if (this.child === child) {
        this.base = this.token = this.child = null
        this.onExit()
      }
    })
    const lines = readline.createInterface({ input: child.stdout })
    try {
      const handshake = Promise.race([
        once(lines, 'line'),
        once(child, 'exit').then(() => { throw new Error('本机服务提前退出。') }),
        delay(12000, null, { ref: false }).then(() => { throw new Error('本机服务启动超时。') }),
      ])
      child.stdin.write(token + '\n')
      const [line] = await handshake
      const { port } = JSON.parse(line)
      if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('本机服务端口无效。')
      const base = 'http://127.0.0.1:' + port
      for (let attempt = 0; attempt < 80 && this.child === child; attempt++) {
        try {
          const response = await fetch(base + '/v1/health', {
            headers: { Authorization: 'Bearer ' + token },
            signal: AbortSignal.timeout(500),
          })
          if (response.ok && (await response.json()).ready) {
            this.base = base
            this.token = token
            return
          }
        } catch { /* Wait for the socket to finish startup. */ }
        await delay(100)
      }
      throw new Error('本机服务未就绪。')
    } catch (error) {
      child.stdin.end()
      child.kill()
      if (this.child === child) this.base = this.token = this.child = null
      if (error.code === 'ENOENT') throw new Error('找不到仓库 Python 环境，请先安装桌面依赖。')
      throw new Error('本机服务启动失败，请检查 Python 环境后重试。')
    } finally {
      lines.close()
    }
  }

  async fetch(route, options = {}) {
    if (!this.base) throw new Error('本机服务连接已中断。')
    return fetch(this.base + '/v1' + route, {
      ...options, redirect: 'error',
      headers: { Authorization: 'Bearer ' + this.token, ...options.headers },
    })
  }

  async request(route, body, method = body === undefined ? 'GET' : 'POST') {
    const response = await this.fetch(route, body === undefined ? { method } : {
      method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
    const value = await response.json()
    return response.ok ? { ok: true, value } : {
      ok: false, code: value.code, message: value.message || '本机服务拒绝了操作。',
    }
  }

  async close() {
    if (this.starting) await this.starting.catch(() => {})
    const child = this.child
    if (!child) return
    try {
      if (this.base) await this.fetch('/shutdown', { method: 'POST', signal: AbortSignal.timeout(18000) })
    } catch { /* Closing the pipe also requests shutdown. */ }
    if (child.exitCode !== null) return
    const exit = once(child, 'exit')
    child.stdin.end()
    if (!(await Promise.race([exit.then(() => true), delay(8000, false, { ref: false })]))) {
      child.kill()
      await exit
    }
  }
}

module.exports = { LocalBackend }
