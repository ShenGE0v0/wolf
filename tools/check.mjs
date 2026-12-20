#!/usr/bin/env node
/**
 * Dive 站点静态体检（零依赖，仅使用 Node 内置模块，Node 18+）。
 *
 * 用法：node tools/check.mjs
 * 退出码：0 = 全部通过；1 = 存在失败项。
 *
 * 检查内容：
 *   1. 关键文件存在且非空；
 *   2. index.html 中本地 src / href / data-src / poster 引用存在；
 *   3. site.css 中 url(...) 本地资源存在；
 *   4. 各 HTML 文档内无重复 id；
 *   5. site.js 与内联 classic script 的语法（node:vm 编译，不执行）；
 *   6. index.html 的 #dive 保持 preload="none" + data-src="assets/dive.mp4" 架构；
 *   7. site.js 保留 MIN_PRELOAD_MS=6000 与 fetch / Blob 整文件预加载标记；
 *
 * 站内根绝对链接（如 /dive/、/dive-v2/）是部署路径：若仓库根目录下不存在对应目录，
 * 仅作为提示跳过，不计为本地引用失败；存在时仍会按本地目标校验。
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

const KEY_FILES = [
  'index.html',
  'site.css',
  'site.js',
  'assets/favicon.svg',
  'assets/dive.mp4',
  'assets/standby.mp4',
  'assets/168.jpg',
  'assets/35.jpg',
  'assets/68.jpg',
  'assets/119.jpg',
];
const HTML_FILES = ['index.html'];
const CSS_FILE = 'site.css';
const JS_FILE = 'site.js';
const DIVIDER = '----------------------------------------------------------------';
const REF_ATTRS = ['src', 'href', 'data-src', 'poster'];
const EXTERNAL_RE = /^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|\/\/)/;
const CLASSIC_JS_TYPES = new Set([
  '',
  'text/javascript',
  'application/javascript',
  'text/ecmascript',
  'application/ecmascript',
  'application/x-javascript',
]);

const checks = [];
const notes = [];

function addCheck(label, ok, detail, issues) {
  checks.push({ label: label, ok: ok, detail: detail, issues: issues || [] });
}

function addNote(text) {
  if (!notes.includes(text)) notes.push(text);
}

function lineAt(text, index) {
  let line = 1;
  for (let i = 0; i < index && i < text.length; i++) {
    if (text.charCodeAt(i) === 10) line++;
  }
  return line;
}

function relOf(abs) {
  return path.relative(ROOT, abs).split(path.sep).join('/') || '.';
}

function isOutsideRoot(abs) {
  const rel = path.relative(ROOT, abs);
  return rel === '..' || rel.startsWith('..' + path.sep) || path.isAbsolute(rel);
}

function readText(relPath) {
  const abs = path.join(ROOT, relPath);
  try {
    const stat = fs.statSync(abs);
    if (!stat.isFile()) return { ok: false, error: '不是普通文件', abs: abs };
    return { ok: true, text: fs.readFileSync(abs, 'utf8'), abs: abs, stat: stat };
  } catch (err) {
    return { ok: false, error: err.code === 'ENOENT' ? '文件不存在' : err.message, abs: abs };
  }
}

function localTargetExists(absPath) {
  try {
    const st = fs.statSync(absPath);
    if (st.isFile()) return true;
    if (st.isDirectory()) return fs.existsSync(path.join(absPath, 'index.html'));
    return false;
  } catch (err) {
    return false;
  }
}

/* ---------------------------- 轻量 HTML 扫描 ---------------------------- */

function parseAttrs(attrText) {
  const attrs = Object.create(null);
  const re = /([^\s"'<>\/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>]+)))?/g;
  let m;
  while ((m = re.exec(attrText))) {
    const name = m[1].toLowerCase();
    let value = '';
    if (m[2] !== undefined) value = m[2];
    else if (m[3] !== undefined) value = m[3];
    else if (m[4] !== undefined) value = m[4];
    if (!(name in attrs)) attrs[name] = value;
  }
  return attrs;
}

/**
 * 逐字符扫描开始标签，跳过注释；script / style 的内容按原始文本整体跳过，
 * 不把其中的字符串或选择器误当成 HTML 标签。
 */
function tokenizeHtml(html) {
  const tags = [];
  const scripts = [];
  let i = 0;
  while (i < html.length) {
    const lt = html.indexOf('<', i);
    if (lt === -1) break;
    if (html.startsWith('<!--', lt)) {
      const end = html.indexOf('-->', lt + 4);
      i = end === -1 ? html.length : end + 3;
      continue;
    }
    const next = html[lt + 1];
    if (next === undefined || !/[a-zA-Z]/.test(next)) {
      i = lt + 1;
      continue;
    }
    const nameMatch = /^([a-zA-Z][\w:-]*)/.exec(html.slice(lt + 1, lt + 81));
    if (!nameMatch) {
      i = lt + 1;
      continue;
    }
    const name = nameMatch[1].toLowerCase();
    let j = lt + 1 + nameMatch[1].length;
    let quote = null;
    for (; j < html.length; j++) {
      const ch = html[j];
      if (quote) {
        if (ch === quote) quote = null;
      } else if (ch === '"' || ch === "'") {
        quote = ch;
      } else if (ch === '>') {
        break;
      }
    }
    if (j >= html.length) break;
    const attrText = html.slice(lt + 1 + nameMatch[1].length, j);
    const attrs = parseAttrs(attrText);
    const tag = { name: name, attrs: attrs, line: lineAt(html, lt), index: lt };
    tags.push(tag);
    let nextIndex = j + 1;
    if (name === 'script' || name === 'style') {
      const rest = html.slice(j + 1);
      const closeRe = new RegExp('</' + name + '\\s*>', 'i');
      const m = closeRe.exec(rest);
      const content = m ? rest.slice(0, m.index) : rest;
      if (name === 'script') {
        const hasSrc = attrs.src !== undefined && attrs.src.trim() !== '';
        scripts.push({ attrs: attrs, content: content, line: tag.line, inline: !hasSrc });
      }
      nextIndex = m ? j + 1 + m.index + m[0].length : html.length;
    }
    i = nextIndex;
  }
  return { tags: tags, scripts: scripts };
}

function loadDoc(relPath) {
  const read = readText(relPath);
  const base = { relPath: relPath, absPath: path.join(ROOT, relPath), text: '', tags: [], scripts: [] };
  if (!read.ok) return Object.assign(base, { loaded: false, error: relPath + ': ' + read.error });
  const parsed = tokenizeHtml(read.text);
  return Object.assign(base, { loaded: true, error: null, text: read.text, tags: parsed.tags, scripts: parsed.scripts });
}

/* ------------------------------- 各项检查 ------------------------------- */

function checkKeyFiles() {
  const issues = [];
  for (const relPath of KEY_FILES) {
    const abs = path.join(ROOT, relPath);
    try {
      const st = fs.statSync(abs);
      if (!st.isFile()) issues.push(relPath + ': 不是普通文件');
      else if (st.size === 0) issues.push(relPath + ': 文件为空（0 字节）');
    } catch (err) {
      issues.push(relPath + ': ' + (err.code === 'ENOENT' ? '文件不存在' : err.message));
    }
  }
  const okCount = KEY_FILES.length - issues.length;
  addCheck('关键文件存在且非空', issues.length === 0, okCount + '/' + KEY_FILES.length + ' 个关键文件存在且非空', issues);
}

function checkHtmlReferences(doc) {
  const label = doc.relPath + ' 本地引用';
  if (!doc.loaded) {
    addCheck(label, false, '文档缺失或不可读，无法检查', [doc.error]);
    return;
  }
  const issues = [];
  const skippedDeploy = [];
  let checked = 0;
  let ok = 0;
  let external = 0;
  let anchors = 0;
  const baseDir = path.dirname(doc.absPath);

  for (const tag of doc.tags) {
    for (const attrName of REF_ATTRS) {
      if (!(attrName in tag.attrs)) continue;
      const rawValue = tag.attrs[attrName].trim();
      if (!rawValue) continue;
      const where = doc.relPath + ':' + tag.line + ' <' + tag.name + ' ' + attrName + '="' + rawValue + '">';
      if (EXTERNAL_RE.test(rawValue)) { external++; continue; }
      if (rawValue.startsWith('#')) { anchors++; continue; }
      const cut = rawValue.search(/[?#]/);
      const rawPath = cut === -1 ? rawValue : rawValue.slice(0, cut);
      if (!rawPath) { anchors++; continue; }
      let decodedPath;
      try {
        decodedPath = decodeURIComponent(rawPath);
      } catch (err) {
        checked++;
        issues.push(where + ' URL 编码无效');
        continue;
      }
      if (decodedPath.includes('\0')) {
        checked++;
        issues.push(where + ' 含空字节');
        continue;
      }
      const normalizedPath = decodedPath.replace(/\\/g, '/');
      const isRootAbs = normalizedPath.startsWith('/');
      const isAnchorNav = tag.name === 'a' && attrName === 'href';
      const target = isRootAbs
        ? path.resolve(ROOT, '.' + normalizedPath)
        : path.resolve(baseDir, normalizedPath);
      if (isOutsideRoot(target)) {
        checked++;
        issues.push(where + ' 指向仓库根目录之外（解析为 ' + target + '）');
        continue;
      }
      // 站内根绝对导航链接：指向当前仓库里不存在的部署目录时，按部署路由跳过。
      if (isRootAbs && isAnchorNav && !localTargetExists(target)) {
        skippedDeploy.push(normalizedPath);
        continue;
      }
      checked++;
      if (localTargetExists(target)) {
        ok++;
      } else {
        issues.push(where + ' 指向的本地文件不存在（解析为 ' + relOf(target) + '）');
      }
    }
  }

  const uniqueSkipped = Array.from(new Set(skippedDeploy));
  for (const p of uniqueSkipped) {
    addNote(doc.relPath + ' 的站内绝对链接 ' + p + ' 在当前仓库根目录不存在，按部署路径跳过（不计入本地引用失败）');
  }
  let detail = checked === 0 ? '未发现本地引用' : '本地引用 ' + ok + '/' + checked + ' 个存在';
  if (external) detail += '，忽略外部链接 ' + external + ' 个';
  if (anchors) detail += '，忽略页内锚点 ' + anchors + ' 个';
  if (uniqueSkipped.length) detail += '，跳过部署绝对链接 ' + uniqueSkipped.join('、');
  addCheck(label, issues.length === 0, detail, issues);
}

function checkCssReferences() {
  const label = CSS_FILE + ' 资源引用';
  const read = readText(CSS_FILE);
  if (!read.ok) {
    addCheck(label, false, CSS_FILE + ' 缺失或不可读，无法检查', [CSS_FILE + ': ' + read.error]);
    return;
  }
  const text = read.text;
  const cleanCss = text.replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, ' '));
  const baseDir = path.dirname(read.abs);
  const issues = [];
  let checked = 0;
  let ok = 0;
  let ignored = 0;
  const re = /url\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*?))\s*\)/gi;
  let m;
  while ((m = re.exec(cleanCss))) {
    const rawValue = (m[1] !== undefined ? m[1] : m[2] !== undefined ? m[2] : m[3] !== undefined ? m[3] : '').trim();
    if (!rawValue) continue;
    if (/^(?:data:|[a-zA-Z][a-zA-Z0-9+.-]*:|\/\/|#)/.test(rawValue)) { ignored++; continue; }
    const cut = rawValue.search(/[?#]/);
    const rawPath = cut === -1 ? rawValue : rawValue.slice(0, cut);
    if (!rawPath) continue;
    const line = lineAt(cleanCss, m.index);
    const where = CSS_FILE + ':' + line + ' url(' + rawValue + ')';
    let decodedPath;
    try {
      decodedPath = decodeURIComponent(rawPath);
    } catch (err) {
      checked++;
      issues.push(where + ' URL 编码无效');
      continue;
    }
    const normalizedPath = decodedPath.replace(/\\/g, '/');
    const target = normalizedPath.startsWith('/')
      ? path.resolve(ROOT, '.' + normalizedPath)
      : path.resolve(baseDir, normalizedPath);
    checked++;
    if (isOutsideRoot(target)) {
      issues.push(where + ' 指向仓库根目录之外（解析为 ' + target + '）');
      continue;
    }
    if (localTargetExists(target)) ok++;
    else issues.push(where + ' 指向的本地资源不存在（解析为 ' + relOf(target) + '）');
  }
  let detail = checked === 0 ? '未发现本地 url(...) 资源' : 'url(...) 本地资源 ' + ok + '/' + checked + ' 个存在';
  if (ignored) detail += '，忽略 data:/外链等 ' + ignored + ' 个';
  addCheck(label, issues.length === 0, detail, issues);
}

function checkDuplicateIds(docs) {
  const issues = [];
  const parts = [];
  for (const doc of docs) {
    if (!doc.loaded) {
      issues.push(doc.relPath + ': 文档缺失或不可读，无法检查重复 id');
      continue;
    }
    const seen = new Map();
    for (const tag of doc.tags) {
      if (!('id' in tag.attrs)) continue;
      const id = tag.attrs.id;
      if (id === '') continue;
      if (!seen.has(id)) seen.set(id, []);
      seen.get(id).push(tag.line);
    }
    parts.push(doc.relPath + ' ' + seen.size + ' 个 id');
    for (const entry of seen) {
      if (entry[1].length > 1) {
        issues.push(doc.relPath + ' 重复 id "' + entry[0] + '"（第 ' + entry[1].join('、') + ' 行）');
      }
    }
  }
  const detail = parts.length
    ? parts.join('，') + (issues.length === 0 ? '，无重复' : '，发现 ' + issues.length + ' 处问题')
    : '无可用文档';
  addCheck('重复 id', issues.length === 0, detail, issues);
}

function checkScriptSyntax(docs) {
  const issues = [];
  const checked = [];
  const jsRead = readText(JS_FILE);
  if (!jsRead.ok) {
    issues.push(JS_FILE + ': ' + jsRead.error + '，无法检查语法');
  } else {
    try {
      new vm.Script(jsRead.text, { filename: JS_FILE });
      checked.push(JS_FILE);
    } catch (err) {
      issues.push(JS_FILE + ' 语法错误: ' + err.message);
    }
  }
  for (const doc of docs) {
    if (!doc.loaded) continue;
    doc.scripts.forEach(function (script, idx) {
      if (!script.inline) return; // 外部脚本：site.js 已单独检查
      const type = (script.attrs.type || '').trim().toLowerCase();
      const position = doc.relPath + ' 内联脚本#' + (idx + 1) + '（第 ' + script.line + ' 行）';
      if (type === 'module') {
        addNote(position + ' 为 module 类型，本检查只用 vm.Script 校验 classic script，未检查该段');
        return;
      }
      if (!CLASSIC_JS_TYPES.has(type)) return; // application/json、text/template 等非 JS 可执行块
      if (!script.content.trim()) return;
      try {
        new vm.Script(script.content, { filename: doc.relPath + ' [inline script #' + (idx + 1) + ']' });
        checked.push(position);
      } catch (err) {
        issues.push(position + ' 语法错误: ' + err.message);
      }
    });
  }
  const detail = checked.length ? '通过：' + checked.join('；') : '未发现可检查的脚本';
  addCheck('脚本语法', issues.length === 0, detail, issues);
}

function stripJsComments(code) {
  let out = '';
  let i = 0;
  while (i < code.length) {
    const ch = code[i];
    const next = code[i + 1];
    if (ch === "'" || ch === '"' || ch === '`') {
      const quote = ch;
      out += ch;
      i++;
      while (i < code.length) {
        const c = code[i];
        out += c;
        if (c === '\\' && i + 1 < code.length) {
          out += code[i + 1];
          i += 2;
          continue;
        }
        i++;
        if (c === quote) break;
      }
      continue;
    }
    if (ch === '/' && next === '/') {
      i += 2;
      while (i < code.length && code[i] !== '\n') i++;
      continue;
    }
    if (ch === '/' && next === '*') {
      i += 2;
      while (i < code.length && !(code[i] === '*' && code[i + 1] === '/')) {
        if (code[i] === '\n') out += '\n';
        i++;
      }
      i += 2;
      continue;
    }
    out += ch;
    i++;
  }
  return out;
}

function checkMainVideoPreload(indexDoc) {
  const issues = [];
  if (!indexDoc.loaded) {
    issues.push('index.html 缺失或不可读，无法检查主视频与待机视频');
  } else {
    const expectedVideos = [
      { id: 'dive', dataSrc: 'assets/dive.mp4' },
      { id: 'standby', dataSrc: 'assets/standby.mp4' },
    ];
    for (const spec of expectedVideos) {
      const matches = indexDoc.tags.filter(function (t) { return t.attrs.id === spec.id; });
      if (matches.length === 0) {
        issues.push('index.html 中找不到 id="' + spec.id + '" 的元素');
        continue;
      }
      const el = matches[0];
      const at = 'index.html 第 ' + el.line + ' 行 #' + spec.id + ' ';
      if (el.name !== 'video') issues.push(at + '不是 <video>（实际为 <' + el.name + '>）');
      if (el.attrs.preload !== 'none') {
        issues.push(at + '的 preload 应为 "none"（实际：' + (el.attrs.preload === undefined ? '未设置' : '"' + el.attrs.preload + '"') + '）');
      }
      if (el.attrs['data-src'] !== spec.dataSrc) {
        issues.push(at + '的 data-src 应为 "' + spec.dataSrc + '"（实际：' + (el.attrs['data-src'] === undefined ? '未设置' : '"' + el.attrs['data-src'] + '"') + '）');
      }
      if (el.attrs.src !== undefined && el.attrs.src.trim() !== '') {
        issues.push(at + '不应同时设置 src（会绕过延迟加载，实际 src="' + el.attrs.src + '"）');
      }
    }
  }
  const detail = issues.length === 0
    ? 'index.html #dive 与 #standby 均为 <video>，preload="none"、使用 data-src 且未设置 src'
    : '发现 ' + issues.length + ' 项预加载架构异常';
  addCheck('主视频预加载架构', issues.length === 0, detail, issues);
}

function checkPreloadMarkers() {
  const issues = [];
  const jsRead = readText(JS_FILE);
  if (!jsRead.ok) {
    addCheck('预加载策略标记', false, JS_FILE + ' 缺失或不可读，无法检查', [JS_FILE + ': ' + jsRead.error]);
    return;
  }
  const text = stripJsComments(jsRead.text);
  const found = [];
  if (/MIN_PRELOAD_MS\s*=\s*6000(?![0-9])/.test(text)) found.push('MIN_PRELOAD_MS=6000');
  else issues.push('site.js 缺少 MIN_PRELOAD_MS=6000（最短预载等待已变化或变量被重命名）');
  if (/\bfetch\s*\(/.test(text)) found.push('fetch');
  else issues.push('site.js 缺少 fetch(...) 调用（应整文件抓取视频）');
  if (/\bBlob\b/.test(text)) found.push('Blob');
  else issues.push('site.js 缺少 Blob（应以 Blob 承载完整视频）');
  addCheck('预加载策略标记', issues.length === 0, 'site.js 包含 ' + (found.length ? found.join('、') : '—'), issues);
}

/* --------------------------------- 主流程 --------------------------------- */

function main() {
  checkKeyFiles();
  const docs = HTML_FILES.map(loadDoc);
  const indexDoc = docs[0];

  for (const doc of docs) checkHtmlReferences(doc);
  checkCssReferences();
  checkDuplicateIds(docs);
  checkScriptSyntax(docs);
  checkMainVideoPreload(indexDoc);
  checkPreloadMarkers();

  const lines = [];
  lines.push('Dive 站点静态体检');
  lines.push('仓库根目录: ' + ROOT);
  lines.push(DIVIDER);
  for (const c of checks) {
    lines.push((c.ok ? '[通过] ' : '[失败] ') + c.label + '：' + c.detail);
    for (const issue of c.issues) lines.push('       - ' + issue);
  }
  if (notes.length) {
    lines.push('提示：');
    for (const n of notes) lines.push('  · ' + n);
  }
  const passed = checks.filter(function (c) { return c.ok; }).length;
  const failed = checks.length - passed;
  lines.push(DIVIDER);
  lines.push('共 ' + checks.length + ' 项：通过 ' + passed + '，失败 ' + failed + (notes.length ? '，提示 ' + notes.length + ' 条' : ''));
  lines.push(failed === 0 ? '体检通过：站点基线与预加载架构符合预期。' : '体检未通过：' + failed + ' 项失败，请查看上方 [失败] 项。');
  process.stdout.write(lines.join('\n') + '\n');
  process.exitCode = failed === 0 ? 0 : 1;
}

try {
  main();
} catch (err) {
  console.error('体检脚本运行异常: ' + (err && err.stack ? err.stack : err));
  process.exitCode = 1;
}
