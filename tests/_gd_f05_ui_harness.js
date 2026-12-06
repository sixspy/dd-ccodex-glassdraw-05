/* gd_f05 页面渲染夹具：在 Node vm 中加载真实前端视图，用最小 Vue h 桩驱动
 * setup/onMounted/render，输出页面表格的真实文本。
 * 用法:
 *   node _gd_f05_ui_harness.js <payload.json> [gauges|shipping]
 * gauges  payload: { rows, pending, summary, chronicle }
 * shipping payload: { lots }
 */
"use strict";

const fs = require("fs");
const vm = require("vm");
const path = require("path");

const payloadPath = process.argv[2];
const viewName = process.argv[3] || "gauges";
const payload = JSON.parse(fs.readFileSync(payloadPath, "utf8"));

const viewFile =
  viewName === "shipping"
    ? path.resolve(__dirname, "..", "frontend", "js", "views", "shipping.js")
    : path.resolve(__dirname, "..", "frontend", "js", "views", "gauges.js");
const viewSrc = fs.readFileSync(viewFile, "utf8");

function normalizeChildren(input) {
  const out = [];
  const walk = (ch) => {
    if (ch === null || ch === undefined || ch === false || ch === true) return;
    if (Array.isArray(ch)) {
      ch.forEach(walk);
      return;
    }
    if (typeof ch === "string" || typeof ch === "number" || typeof ch === "bigint") {
      out.push({ text: String(ch) });
      return;
    }
    if (ch && typeof ch === "object" && "tag" in ch) out.push(ch);
  };
  walk(input);
  return out;
}

function h(tag, props, ...children) {
  return { tag, props: props || {}, children: normalizeChildren(children) };
}

let mountedFn = null;
const VueStub = {
  defineComponent: (c) => c,
  ref: (v) => ({ value: v }),
  onMounted: (fn) => {
    mountedFn = fn;
  },
  h,
};

const gaugesApi = {
  list: async () => ({ items: payload.rows || [], pending: payload.pending || [] }),
  summary: async () => payload.summary || {},
  chronicle: async () => ({ items: payload.chronicle || [] }),
  create: async () => ({ ok: true }),
  markReturn: async () => ({ ok: true }),
  reconcile: async () => ({ ok: true }),
};
const shippingApi = {
  lots: async () => ({ items: payload.lots || [] }),
  slots: async () => ({ items: payload.slots || [] }),
  stress: async () => ({ ok: true }),
  stamp: async () => ({ ok: true }),
  outCount: async () => ({ ok: true }),
};

const glassApiStub = viewName === "shipping" ? { shipping: shippingApi } : { gauges: gaugesApi };
const windowObj = {};
const sandbox = {
  Vue: VueStub,
  GlassApi: glassApiStub,
  window: windowObj,
  console,
  JSON,
  Number,
  String,
  Boolean,
  Array,
  Object,
  Promise,
  setTimeout,
  clearTimeout,
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(viewSrc, sandbox, { filename: viewFile });

const viewGlobal =
  viewName === "shipping" ? windowObj.GlassShippingView : windowObj.GlassGaugesView;
if (!viewGlobal) {
  console.error(`${viewName} 视图未注册`);
  process.exit(2);
}

function textOf(node) {
  if (node == null) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (node.text !== undefined && node.tag === undefined) return node.text;
  let out = "";
  for (const ch of node.children || []) out += textOf(ch);
  return out;
}

function findAll(node, tag, acc) {
  acc = acc || [];
  if (!node || typeof node !== "object") return acc;
  if (node.tag === tag) acc.push(node);
  for (const ch of node.children || []) findAll(ch, tag, acc);
  return acc;
}

function cellTexts(trNode) {
  return findAll(trNode, "td").map((td) => textOf(td).replace(/\s+/g, " ").trim());
}

(async () => {
  const setupResult = viewGlobal.setup();
  const render = typeof setupResult === "function" ? setupResult : setupResult.render;
  if (mountedFn) await mountedFn();
  await new Promise((r) => setTimeout(r, 0));
  const tree = render();

  const tables = findAll(tree, "table").map((table) => {
    const headers = findAll(table, "th").map((th) => textOf(th).replace(/\s+/g, " ").trim());
    const tbody = findAll(table, "tbody")[0];
    const trs = tbody ? findAll(tbody, "tr") : findAll(table, "tr");
    const rows = trs.map((tr) => {
      const cells = cellTexts(tr);
      const keyProp = tr.props && tr.props.key != null ? String(tr.props.key) : "";
      return { key: keyProp, cells };
    });
    return { headers, rows };
  });

  const pageText = textOf(tree).replace(/\s+/g, " ").trim();
  const result = {
    view: viewName,
    tables,
    pageText,
    has_pending_section: pageText.includes("影子待测") || pageText.includes("待测条"),
    has_chronicle_section: pageText.includes("编年"),
    has_wall_reference: pageText.includes("壁厚") && (pageText.includes("引用") || pageText.includes("实测") || pageText.includes("拦截")),
  };
  process.stdout.write(JSON.stringify(result));
})().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
