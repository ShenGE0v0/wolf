#!/usr/bin/env node
/**
 * Dive 本地静态开发服务器（只使用 Node 内置模块，Node 18+）。
 *
 * 用法：
 *   node tools/serve.mjs                 # http://127.0.0.1:4173/
 *   npm run dev                          # 同上
 *   HOST=0.0.0.0 PORT=8080 node tools/serve.mjs
 *
 * 环境变量：
 *   HOST  监听地址，默认 127.0.0.1
 *   PORT  监听端口，默认 4173（0 表示由系统分配临时端口）
 *
 * 行为：
 *   - 站点根目录固定为本仓库根目录（tools/ 的上一级）。
 *   - 仅允许 GET / HEAD，其余方法返回 405。
 *   - / 与目录映射到 index.html；无结尾斜杠的目录会 301 到带斜杠的同名目录。
 *   - 路径先解码再按仓库根目录做包含校验，阻止 ../、编码穿越、反斜杠与符号链接逃逸。
 *   - 所有响应 Cache-Control: no-cache；文件响应带 Accept-Ranges: bytes。
 *   - 单段 Range（bytes=a-b / a- / -n）返回 206；越界返回 416（Content-Range: bytes *\/大小）。
 *     多段范围或语法不合法的 Range 头按 RFC 9110 忽略，回退为 200 完整响应。
 *   - SIGINT / SIGTERM 时停止接收新连接并尽快退出。
 */
import http from 'node:http';
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const ROOT_REAL = await fsp.realpath(ROOT).catch(() => ROOT);
const IS_WIN = process.platform === 'win32';

const HOST = (process.env.HOST ?? '').trim() || '127.0.0.1';
const RAW_PORT = (process.env.PORT ?? '').trim() || '4173';
const PORT = Number(RAW_PORT);
if (!/^\d+$/.test(RAW_PORT) || !Number.isInteger(PORT) || PORT < 0 || PORT > 65535) {
  console.error(`[dive] 无效的 PORT="${RAW_PORT}"，应为 0–65535 的整数。`);
  process.exit(1);
}

/** 扩展名 → Content-Type（小写扩展名）。文本类统一带 charset=utf-8。 */
const MIME = new Map(Object.entries({
  '.html': 'text/html; charset=utf-8',
  '.htm': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.cjs': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.map': 'application/json; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
  '.md': 'text/markdown; charset=utf-8',
  '.xml': 'application/xml; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.png': 'image/png',
  '.gif': 'image/gif',
  '.webp': 'image/webp',
  '.avif': 'image/avif',
  '.ico': 'image/x-icon',
  '.mp4': 'video/mp4',
  '.m4v': 'video/mp4',
  '.webm': 'video/webm',
  '.mov': 'video/quicktime',
  '.ogv': 'video/ogg',
  '.ogg': 'audio/ogg',
  '.mp3': 'audio/mpeg',
  '.wav': 'audio/wav',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
  '.otf': 'font/otf',
  '.wasm': 'application/wasm',
}));

const mimeFor = (filePath) => MIME.get(path.extname(filePath).toLowerCase()) || 'application/octet-stream';

/** child 是否位于 parent 之内（含 parent 本身）；Windows 下大小写不敏感。 */
function isInside(parent, child) {
  const p = IS_WIN ? parent.toLowerCase() : parent;
  const c = IS_WIN ? child.toLowerCase() : child;
  const rel = path.relative(p, c);
  return rel === '' || (rel !== '..' && !rel.startsWith('..' + path.sep) && !path.isAbsolute(rel));
}

/**
 * 把请求目标解析为仓库内的绝对路径。
 * 返回值：{ abs, decodedPath, search, trailingSlash } 或 { error: 400 | 403 }。
 */
function resolveRequestPath(rawUrl) {
  let target = rawUrl || '/';
  let search = '';

  // 兼容代理风格的绝对形式请求目标：GET http://host/assets HTTP/1.1
  if (/^https?:\/\//i.test(target)) {
    try {
      const u = new URL(target);
      target = u.pathname;
      search = u.search;
    } catch {
      return { error: 400 };
    }
  } else {
    const qi = target.indexOf('?');
    if (qi !== -1) {
      search = target.slice(qi);
      target = target.slice(0, qi);
    }
  }
  const hi = target.indexOf('#');
  if (hi !== -1) target = target.slice(0, hi);

  if (!target.startsWith('/')) return { error: 400 };

  let decoded;
  try {
    decoded = decodeURIComponent(target);
  } catch {
    return { error: 400 }; // 非法百分号编码
  }
  if (decoded.includes('\0')) return { error: 400 };

  // Windows 把反斜杠视为分隔符，这里统一成 / 后再做分段检查。
  const normalized = decoded.replace(/\\/g, '/');
  const segments = normalized.split('/');
  // 显式拒绝 .. 段（不论出现在哪一层）。
  if (segments.some((seg) => seg === '..')) return { error: 403 };
  // 不对外暴露 .git、.env、点文件等开发期内容（. 与 .. 单独处理）。
  if (segments.some((seg) => seg.startsWith('.') && seg !== '.' && seg !== '..')) return { error: 403 };

  const relative = normalized.replace(/^\/+/, '');
  const abs = path.resolve(ROOT, relative);
  if (!isInside(ROOT, abs)) return { error: 403 };

  return {
    abs,
    decodedPath: normalized,
    search,
    trailingSlash: normalized.endsWith('/'),
  };
}

/** 对已存在的路径做 realpath 校验，防止符号链接指向仓库之外或点目录。 */
async function realPathInsideRoot(abs) {
  let real;
  try {
    real = await fsp.realpath(abs);
  } catch {
    return false;
  }
  if (!isInside(ROOT_REAL, real)) return false;
  const rel = path.relative(ROOT_REAL, real);
  if (rel && rel.split(path.sep).some((seg) => seg.startsWith('.') && seg !== '.' && seg !== '..')) {
    return false;
  }
  return true;
}

/** 发送纯文本响应；HEAD 只发头部。所有响应统一 no-cache。 */
function sendText(req, res, status, text, extraHeaders = {}) {
  const body = Buffer.from(text, 'utf8');
  const headers = {
    'Content-Type': 'text/plain; charset=utf-8',
    'Content-Length': body.length,
    'Cache-Control': 'no-cache',
    'X-Content-Type-Options': 'nosniff',
    ...extraHeaders,
  };
  res.writeHead(status, headers);
  if ((req.method || 'GET') === 'HEAD') res.end();
  else res.end(body);
}

/**
 * 解析单段 Range 头。
 * 返回 { start, end } 表示可满足的字节范围；'unsatisfiable' 表示应回 416；
 * null 表示范围语法无效或不是单段 bytes 范围，忽略该头并返回 200 完整内容。
 */
function parseRange(header, size) {
  if (typeof header !== 'string') return null;
  const value = header.trim();
  if (!/^bytes=/i.test(value)) return null;
  const spec = value.slice(6).trim();
  if (spec.includes(',')) return null; // 多段范围：不支持，忽略并回退 200
  const m = /^(\d*)-(\d*)$/.exec(spec);
  if (!m) return null;
  const [, startStr, endStr] = m;
  if (startStr === '' && endStr === '') return null;
  if (size <= 0) return 'unsatisfiable';

  let start;
  let end;
  if (startStr === '') {
    // 后缀范围：bytes=-N，取末尾 N 字节
    const suffix = Number(endStr);
    if (suffix === 0) return 'unsatisfiable';
    if (!Number.isFinite(suffix)) {
      start = 0;
    } else {
      start = Math.max(0, size - suffix);
    }
    end = size - 1;
  } else {
    start = Number(startStr);
    if (!Number.isFinite(start) || start >= size) return 'unsatisfiable';
    if (endStr === '') {
      end = size - 1;
    } else {
      const last = Number(endStr);
      if (!Number.isFinite(last) || last < start) return 'unsatisfiable';
      end = Math.min(last, size - 1);
    }
  }
  return { start, end };
}

/** 流式发送文件区间 [start, end]（闭区间）；待文件打开成功后再写响应头，便于打开失败时返回 500。 */
function streamFile(req, res, filePath, start, end, status, headers) {
  const stream = fs.createReadStream(filePath, { start, end });
  stream.once('open', () => {
    if (res.destroyed || res.writableEnded) {
      stream.destroy();
      return;
    }
    res.writeHead(status, headers);
    stream.pipe(res);
  });
  stream.on('error', (err) => {
    console.error(`[dive] 读取文件失败: ${filePath}: ${err.message}`);
    if (!res.headersSent) sendText(req, res, 500, '500 Internal Server Error');
    else res.destroy();
  });
  res.on('close', () => {
    if (!res.writableEnded) stream.destroy();
  });
}

async function serveFile(req, res, filePath, stat) {
  const isHead = (req.method || 'GET') === 'HEAD';
  const baseHeaders = {
    'Content-Type': mimeFor(filePath),
    'Cache-Control': 'no-cache',
    'Accept-Ranges': 'bytes',
    'Last-Modified': stat.mtime.toUTCString(),
    'X-Content-Type-Options': 'nosniff',
  };

  const rangeHeader = req.headers.range;
  if (rangeHeader !== undefined) {
    const range = parseRange(rangeHeader, stat.size);
    if (range === 'unsatisfiable') {
      const message = `416 Range Not Satisfiable：请求范围超出文件大小（${stat.size} 字节）`;
      sendText(req, res, 416, message, {
        'Accept-Ranges': 'bytes',
        'Content-Range': `bytes */${stat.size}`,
      });
      return;
    }
    if (range) {
      const { start, end } = range;
      const headers = {
        ...baseHeaders,
        'Content-Range': `bytes ${start}-${end}/${stat.size}`,
        'Content-Length': end - start + 1,
      };
      if (isHead) {
        res.writeHead(206, headers);
        res.end();
        return;
      }
      streamFile(req, res, filePath, start, end, 206, headers);
      return;
    }
    // range === null：忽略无效/多段 Range，按完整文件响应
  }

  const headers = {
    ...baseHeaders,
    'Content-Length': stat.size,
  };
  if (isHead || stat.size === 0) {
    res.writeHead(200, headers);
    res.end();
    return;
  }
  streamFile(req, res, filePath, 0, stat.size - 1, 200, headers);
}

async function handleRequest(req, res) {
  const method = req.method || 'GET';
  if (method !== 'GET' && method !== 'HEAD') {
    sendText(req, res, 405, '405 Method Not Allowed：仅支持 GET 与 HEAD', { Allow: 'GET, HEAD' });
    return;
  }

  const resolved = resolveRequestPath(req.url || '/');
  if (resolved.error) {
    const status = resolved.error;
    const text = status === 403
      ? '403 Forbidden：非法路径'
      : '400 Bad Request：无法解析的请求路径';
    sendText(req, res, status, text);
    return;
  }

  let { abs, trailingSlash } = resolved;
  let stat;
  try {
    stat = await fsp.stat(abs);
  } catch {
    sendText(req, res, 404, '404 Not Found');
    return;
  }
  if (!(await realPathInsideRoot(abs))) {
    sendText(req, res, 403, '403 Forbidden：非法路径');
    return;
  }

  if (stat.isDirectory()) {
    if (!trailingSlash) {
      // /assets → /assets/（折叠多斜杠防止协议相对跳转，保留查询串且避免二次编码 %）
      const encodedSegments = resolved.decodedPath
        .split('/')
        .filter((seg) => seg !== '')
        .map((seg) => encodeURIComponent(seg));
      const safeSearch = resolved.search
        ? resolved.search
          .replace(/[\x00-\x1f\x7f]/g, '')
          .replace(/[^\x21-\x7e]/g, (ch) => encodeURIComponent(ch))
        : '';
      const location = '/' + (encodedSegments.length ? encodedSegments.join('/') + '/' : '') + safeSearch;
      sendText(req, res, 301, `301 Moved Permanently：正在跳转到 ${location}`, { Location: location });
      return;
    }
    abs = path.join(abs, 'index.html');
    try {
      stat = await fsp.stat(abs);
    } catch {
      sendText(req, res, 404, '404 Not Found：目录下没有 index.html');
      return;
    }
    if (!stat.isFile() || !(await realPathInsideRoot(abs))) {
      sendText(req, res, 404, '404 Not Found');
      return;
    }
  } else if (!stat.isFile()) {
    sendText(req, res, 404, '404 Not Found');
    return;
  }

  await serveFile(req, res, abs, stat);
}

const server = http.createServer((req, res) => {
  const startedAt = Date.now();
  res.once('finish', () => {
    const time = new Date().toTimeString().slice(0, 8);
    console.log(`[${time}] ${req.method} ${req.url} -> ${res.statusCode} (${Date.now() - startedAt} ms)`);
  });
  handleRequest(req, res).catch((err) => {
    console.error('[dive] 请求处理异常:', err);
    if (!res.headersSent) sendText(req, res, 500, '500 Internal Server Error');
    else res.destroy();
  });
});

server.on('clientError', (err, socket) => {
  if (socket.writable) socket.end('HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n');
});

server.on('error', (err) => {
  if (err.code === 'EADDRINUSE') {
    console.error(`[dive] 启动失败：${HOST}:${PORT} 已被占用，请设置其他 PORT 后重试。`);
  } else if (err.code === 'EACCES') {
    console.error(`[dive] 启动失败：没有权限监听 ${HOST}:${PORT}。`);
  } else if (err.code === 'EADDRNOTAVAIL' || err.code === 'ENOTFOUND') {
    console.error(`[dive] 启动失败：无法监听地址 HOST="${HOST}"（${err.code}）。`);
  } else {
    console.error(`[dive] 启动失败：${err.message}`);
  }
  process.exitCode = 1;
});

server.listen(PORT, HOST, () => {
  const address = server.address();
  const actualPort = address && typeof address === 'object' ? address.port : PORT;
  const wildcard = HOST === '0.0.0.0' || HOST === '::' || HOST === '[::]';
  const displayHost = wildcard ? '127.0.0.1' : HOST.includes(':') && !HOST.startsWith('[') ? `[${HOST}]` : HOST;
  const localUrl = `http://${displayHost}:${actualPort}/`;
  console.log('');
  console.log('  Dive 本地静态开发服务器已启动');
  console.log(`  本地 URL : ${localUrl}`);
  if (wildcard) console.log(`  监听地址 : ${HOST}:${actualPort}（其他主机可用本机 IP 访问）`);
  console.log(`  站点根目录: ${ROOT}`);
  console.log('  仅支持 GET / HEAD；按 Ctrl+C 优雅退出');
  console.log('');
});

let shuttingDown = false;
function shutdown(signal) {
  if (shuttingDown) return;
  shuttingDown = true;
  console.log(`\n[dive] 收到 ${signal}，正在关闭服务器…`);
  const force = setTimeout(() => {
    if (typeof server.closeAllConnections === 'function') server.closeAllConnections();
    console.log('[dive] 已强制关闭剩余连接。');
    process.exit(0);
  }, 800);
  force.unref();
  server.close(() => {
    clearTimeout(force);
    console.log('[dive] 服务器已关闭。');
    process.exit(0);
  });
  if (typeof server.closeIdleConnections === 'function') server.closeIdleConnections();
}

process.on('SIGINT', () => shutdown('SIGINT'));
process.on('SIGTERM', () => shutdown('SIGTERM'));
