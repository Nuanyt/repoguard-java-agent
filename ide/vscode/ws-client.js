"use strict";

// 零依赖的最小 RFC6455 客户端：仅用于连接本机回环 IDE Bridge。
// 支持文本帧、mask、分片、ping/pong 与 close；不记录任何消息正文。
const http = require("http");
const crypto = require("crypto");
const { EventEmitter } = require("events");

const MAX_MESSAGE_BYTES = 4 * 1024 * 1024;

class LoopbackWebSocket extends EventEmitter {
  constructor({ host, port, path = "/ui/ide/ws", timeoutMs = 5000 }) {
    super();
    this.host = host;
    this.port = port;
    this.path = path;
    this.timeoutMs = timeoutMs;
    this.socket = null;
    this.ready = false;
    this.closed = false;
    this._buffer = Buffer.alloc(0);
    this._fragments = [];
    this._fragmentBytes = 0;
  }

  connect() {
    const key = crypto.randomBytes(16).toString("base64");
    const expectedAccept = crypto
      .createHash("sha1")
      .update(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11")
      .digest("base64");
    let settled = false;
    const finish = (err) => {
      if (settled) return;
      settled = true;
      if (err) {
        this.emit("error", err);
        this.destroy();
      }
    };
    const req = http.request({
      host: this.host,
      port: this.port,
      path: this.path,
      method: "GET",
      timeout: this.timeoutMs,
      headers: {
        Host: `${this.host}:${this.port}`,
        Connection: "Upgrade",
        Upgrade: "websocket",
        "Sec-WebSocket-Key": key,
        "Sec-WebSocket-Version": "13",
      },
    });
    req.on("timeout", () => finish(new Error("连接 RepoGuard IDE Bridge 超时")));
    req.on("error", (err) => finish(new Error(`无法连接 RepoGuard IDE Bridge：${err.message}`)));
    req.on("response", (res) => {
      res.resume();
      finish(new Error(`WebSocket 握手被拒绝（HTTP ${res.statusCode}）`));
    });
    req.on("upgrade", (res, socket) => {
      if (settled) {
        socket.destroy();
        return;
      }
      const accept = String(res.headers["sec-websocket-accept"] || "");
      if (res.statusCode !== 101 || accept !== expectedAccept) {
        socket.destroy();
        finish(new Error("WebSocket 握手校验失败"));
        return;
      }
      settled = true;
      this.socket = socket;
      this.ready = true;
      socket.setNoDelay(true);
      socket.on("data", (chunk) => this._onData(chunk));
      socket.on("error", () => this._onClose());
      socket.on("close", () => this._onClose());
      socket.on("end", () => this._onClose());
      this.emit("open");
    });
    req.end();
  }

  _onData(chunk) {
    if (this.closed) return;
    this._buffer = Buffer.concat([this._buffer, chunk]);
    if (this._buffer.length > MAX_MESSAGE_BYTES * 2) {
      this._failProtocol("消息超过大小限制");
      return;
    }
    while (true) {
      const frame = this._readFrame();
      if (!frame) return;
      this._handleFrame(frame);
    }
  }

  _readFrame() {
    const buf = this._buffer;
    if (buf.length < 2) return null;
    const b0 = buf[0];
    const b1 = buf[1];
    const fin = (b0 & 0x80) !== 0;
    const opcode = b0 & 0x0f;
    const masked = (b1 & 0x80) !== 0;
    let length = b1 & 0x7f;
    let offset = 2;
    if (length === 126) {
      if (buf.length < offset + 2) return null;
      length = buf.readUInt16BE(offset);
      offset += 2;
    } else if (length === 127) {
      if (buf.length < offset + 8) return null;
      const big = buf.readBigUInt64BE(offset);
      if (big > BigInt(MAX_MESSAGE_BYTES)) {
        this._failProtocol("消息超过大小限制");
        return null;
      }
      length = Number(big);
      offset += 8;
    }
    if (length > MAX_MESSAGE_BYTES) {
      this._failProtocol("消息超过大小限制");
      return null;
    }
    let maskKey = null;
    if (masked) {
      if (buf.length < offset + 4) return null;
      maskKey = buf.subarray(offset, offset + 4);
      offset += 4;
    }
    if (buf.length < offset + length) return null;
    const payload = Buffer.from(buf.subarray(offset, offset + length));
    if (maskKey) {
      for (let i = 0; i < payload.length; i += 1) payload[i] ^= maskKey[i % 4];
    }
    this._buffer = buf.subarray(offset + length);
    return { fin, opcode, payload };
  }

  _handleFrame(frame) {
    const { fin, opcode, payload } = frame;
    if (opcode === 0x8) {
      this._sendRaw(0x8, payload.subarray(0, 2));
      this._onClose();
      return;
    }
    if (opcode === 0x9) {
      this._sendRaw(0xa, payload);
      return;
    }
    if (opcode === 0xa) return;
    if (opcode === 0x1 || opcode === 0x2) {
      this._fragments = [payload];
      this._fragmentBytes = payload.length;
      if (fin) this._flushFragments();
      return;
    }
    if (opcode === 0x0) {
      if (!this._fragments.length) {
        this._failProtocol("收到非法 WebSocket 续帧");
        return;
      }
      this._fragments.push(payload);
      this._fragmentBytes += payload.length;
      if (this._fragmentBytes > MAX_MESSAGE_BYTES) {
        this._failProtocol("消息超过大小限制");
        return;
      }
      if (fin) this._flushFragments();
      return;
    }
    this._failProtocol("收到不支持的 WebSocket 帧");
  }

  _flushFragments() {
    const data = Buffer.concat(this._fragments);
    this._fragments = [];
    this._fragmentBytes = 0;
    this.emit("message", data.toString("utf8"));
  }

  _sendRaw(opcode, payload) {
    if (!this.socket || this.closed) return;
    const data = Buffer.isBuffer(payload) ? payload : Buffer.from(String(payload || ""), "utf8");
    const length = data.length;
    let header;
    if (length < 126) {
      header = Buffer.alloc(2);
      header[1] = 0x80 | length;
    } else if (length < 65536) {
      header = Buffer.alloc(4);
      header[1] = 0x80 | 126;
      header.writeUInt16BE(length, 2);
    } else {
      header = Buffer.alloc(10);
      header[1] = 0x80 | 127;
      header.writeBigUInt64BE(BigInt(length), 2);
    }
    header[0] = 0x80 | (opcode & 0x0f);
    const mask = crypto.randomBytes(4);
    const masked = Buffer.allocUnsafe(length);
    for (let i = 0; i < length; i += 1) masked[i] = data[i] ^ mask[i % 4];
    try {
      this.socket.write(Buffer.concat([header, mask, masked]));
    } catch (_error) {
      this._onClose();
    }
  }

  sendText(text) {
    if (!this.ready || this.closed) throw new Error("IDE Bridge 未连接");
    this._sendRaw(0x1, Buffer.from(String(text), "utf8"));
  }

  close(code = 1000, reason = "") {
    if (this.closed) return;
    const reasonBuf = Buffer.from(String(reason || ""), "utf8").subarray(0, 123);
    const payload = Buffer.alloc(2 + reasonBuf.length);
    payload.writeUInt16BE(code, 0);
    reasonBuf.copy(payload, 2);
    try {
      this._sendRaw(0x8, payload);
    } catch (_error) {
      // 忽略关闭帧发送失败。
    }
    this._onClose();
  }

  destroy() {
    this._onClose();
    if (this.socket) {
      try {
        this.socket.destroy();
      } catch (_error) {
        // 忽略销毁失败。
      }
    }
  }

  _failProtocol(message) {
    this.emit("error", new Error(message));
    this.destroy();
  }

  _onClose() {
    if (this.closed) return;
    this.closed = true;
    this.ready = false;
    if (this.socket) {
      try {
        this.socket.destroy();
      } catch (_error) {
        // 忽略销毁失败。
      }
      this.socket = null;
    }
    this.emit("close");
  }
}

module.exports = { LoopbackWebSocket, MAX_MESSAGE_BYTES };
