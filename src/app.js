/* ============================================================
   分诊台 Triager —— 主应用逻辑
   模块：
   A. 分词与 BM25 检索
   B. 离线基线求解器（规则 + 检索 + 模板，无 LLM）
   C. 决策策略与回复组装
   D. 评测器（指标 / 混淆矩阵 / badcase）
   E. LLM 接入（本地 mock 或 OpenAI 兼容接口）
   F. UI 渲染
   ============================================================ */

const $ = (s, r) => (r || document).querySelector(s);
const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const pct = (x) => (x * 100).toFixed(1) + '%';
const round4 = (x) => (Math.round(x * 10000) / 10000);

/* ---------------- 规则版本：把迭代过程做成可对照的实验 ----------------
   v0 = 初版：没有缺口词表、归因判定顺序里「知识缺失」几乎不会被触发、
        检索结果不按意图过滤（答案会串味）、安全自检只查关键词（会误伤政策原文）。
   v1 = 改进版：引入缺口词表 + 判定优先级 + 意图内检索过滤 + 精确自检。
   两版跑同一套评测集，差异即迭代收益。 */
const RULE_VERSIONS = {
  v0: {
    gapTerms: false, placeAware: false, bugMoney: false, answerFilter: false, oldSafety: true,
    label: 'v0 · 初版规则',
    note: '无缺口词表；归因顺序为「故障→账户级→体验→模糊→常规」；答案不按意图过滤；自检只查关键词，会误伤政策原文里的"承诺"'
  },
  v1: {
    gapTerms: true, placeAware: true, bugMoney: true, answerFilter: true, oldSafety: false,
    label: 'v1 · 改进规则',
    note: '引入缺口词表与判定优先级；答案只引用同意图条目；安全自检改为只扫描 Agent 自述部分，并增加条款号编造检查'
  }
};

const CFG = {
  topK: 3,             // 检索返回条数
  answerTopK: 2,       // 拼进答案的条目数
  confThreshold: 0.35, // 意图置信度低于此值 → 视为未命中
  retrievalMode: 'hybrid', // bm25 | hybrid（bm25 + 同义词扩展）
  enableAttribution: true,
  enableClarify: true,
  enableBugDetect: true,
  enableSelfCheck: true,
  ruleVersion: 'v1',
  provider: 'mock',    // mock | custom
  baseUrl: 'https://api.deepseek.com/v1',
  apiKey: '',
  model: 'deepseek-flash',   // deepseek-chat / deepseek-reasoner 已于 2026-07-24 停用
  thinking: 'disabled',      // 思考模式默认关，保证可复现；开启后 temperature 不生效
  effort: 'high',
  // 默认用 prompts.json 里最新的版本（新增一版 Prompt 不必再手改这里）
  promptVersion: (typeof PROMPT_ORDER !== 'undefined' && PROMPT_ORDER.length ? PROMPT_ORDER[PROMPT_ORDER.length - 1] : 'v3')
};

/* ---------------- A. 分词与检索 ---------------- */
const CJK = /[\u4e00-\u9fa5]/;

/* 同义词扩展词典：用户口语 → 条款书面表述。
   词典本体在 data/synonyms.json（build 时注入，可编辑、可追溯出处）；
   这里只保留扩展逻辑。出处与过拟合说明见 data/synonyms.json 的 meta。 */
const SYNONYMS = (typeof SYNONYMS_DATA !== 'undefined' && SYNONYMS_DATA && SYNONYMS_DATA.terms) ? SYNONYMS_DATA.terms : {};

/* 把查询扩成「原查询 + 同义词补充串」，并记录命中的口语词（用于 UI 展示可解释性） */
function expandQuery(q) {
  const text = String(q || '');
  let extra = '';
  const hits = [];
  Object.keys(SYNONYMS).forEach((k) => {
    if (text.indexOf(k) >= 0) { hits.push(k); extra += ' ' + SYNONYMS[k]; }
  });
  return { extra: extra.trim(), hits: hits };
}

function tokenize(s) {
  const out = [];
  const text = String(s || '').toLowerCase();
  const runs = text.match(/[\u4e00-\u9fa5]+|[a-z0-9]+/g) || [];
  for (const r of runs) {
    if (CJK.test(r)) {
      if (r.length === 1) out.push(r);
      for (let i = 0; i < r.length - 1; i++) out.push(r.slice(i, i + 2));
    } else {
      out.push(r);
    }
  }
  return out;
}

function buildIndex(kb) {
  const docs = kb.entries.map((e) => ({ e, toks: tokenize(e.title + ' ' + e.content + ' ' + e.keywords.join(' ')) }));
  const df = new Map();
  docs.forEach((d) => { new Set(d.toks).forEach((t) => df.set(t, (df.get(t) || 0) + 1)); });
  const N = docs.length;
  const avgdl = docs.reduce((s, d) => s + d.toks.length, 0) / N;
  return { docs, df, N, avgdl };
}
const IDX = buildIndex(KB);

function bm25Tok(qt, idx) {
  const k1 = 1.5, b = 0.75;
  const scores = new Map();
  for (const d of idx.docs) {
    const tf = new Map();
    d.toks.forEach((t) => tf.set(t, (tf.get(t) || 0) + 1));
    let s = 0;
    for (const t of qt) {
      const f = tf.get(t);
      if (!f) continue;
      const n = idx.df.get(t) || 0;
      const idf = Math.log(1 + (idx.N - n + 0.5) / (n + 0.5));
      s += idf * ((f * (k1 + 1)) / (f + k1 * (1 - b + b * d.toks.length / idx.avgdl)));
    }
    scores.set(d.e.id, s);
  }
  return scores;
}

function bm25(q, idx) {
  return bm25Tok(tokenize(q), idx);
}

function retrieve(q, cfg) {
  const raw = bm25Tok(tokenize(q), IDX);
  const ex = (cfg.retrievalMode === 'hybrid') ? expandQuery(q) : { extra: '', hits: [] };
  const synRaw = ex.extra ? bm25Tok(tokenize(ex.extra), IDX) : new Map();
  const ql = String(q).toLowerCase();
  const eql = ex.extra.toLowerCase();
  const scored = IDX.docs.map((d) => {
    let boost = 0;
    let synBoost = 0;
    const matched = [];
    const synMatched = [];
    for (const kw of d.e.keywords) {
      if (kw && ql.indexOf(String(kw).toLowerCase()) >= 0) { boost += 1 + 0.6 * kw.length; matched.push(kw); }
      else if (kw && eql && eql.indexOf(String(kw).toLowerCase()) >= 0) { synBoost += (1 + 0.6 * kw.length) * 0.6; synMatched.push(kw); }
    }
    if (ql.indexOf(String(d.e.title).toLowerCase()) >= 0) boost += 3;
    const bm = raw.get(d.e.id) || 0;
    const synBm = synRaw.get(d.e.id) || 0;
    const score = bm + 0.55 * synBm + boost + synBoost;
    return { entry: d.e, score, matched, synMatched, bm25: bm, synBm25: synBm, boost: boost + synBoost };
  }).filter((x) => x.score > 0).sort((a, b) => b.score - a.score);

  const max = scored.length ? scored[0].score : 0;
  const norm = (x) => (max > 0 ? x.score / max : 0);

  // 意图聚合
  const byIntent = new Map();
  scored.forEach((x) => {
    const cur = byIntent.get(x.entry.intent) || { intent: x.entry.intent, score: 0, entries: [] };
    cur.score += x.score;
    cur.entries.push(x);
    byIntent.set(x.entry.intent, cur);
  });
  const intents = Array.from(byIntent.values()).sort((a, b) => b.score - a.score);
  const topIntent = intents[0] || null;
  const intentConf = topIntent ? Math.min(0.99, topIntent.score / 12) : 0;
  const top = scored.slice(0, cfg.topK).map((x) => ({ ...x, norm: norm(x) }));
  const inScope = top.length > 0 && top[0].score >= 1.0;
  return {
    top,
    scored,
    intent: inScope ? topIntent.intent : 'OUT_OF_SCOPE',
    intentConf,
    intentHits: inScope ? topIntent.entries.slice(0, 3) : [],
    inScope,
    synHits: ex.hits
  };
}

/* ---------------- 检索健康度：模型看到的是不是该看的那条条款 ----------------
   分母 = 金标准里明确引用了某个 KB 条款的条目（note 里写了 KBxxx）；
   分子 = 检索 Top-K 里确实出现了那个条款。
   这是一个**检索侧**指标，与模型预测无关，所以不混进 computeMetrics
   （否则会把"以金标准为预测"的评测器自检从 100% 拉下来）。 */
function goldCitedIds(item) {
  const m = String((item && item.note) || '').match(/KB\d{3}/g);
  return m ? Array.from(new Set(m)) : [];
}

function retrievalHealth(items, cfg) {
  const rows = [];
  (items || []).forEach((it) => {
    const cited = goldCitedIds(it);
    if (!cited.length) return;                       // 金标准没引用条款 → 不进分母
    const r = retrieve(it.q, cfg);
    const got = r.top.map((h) => h.entry.id);
    const hit = cited.some((id) => got.indexOf(id) >= 0);
    rows.push({ id: it.id, q: it.q, cited: cited, got: got, hit: hit });
  });
  const hit = rows.filter((x) => x.hit).length;
  return {
    total: rows.length,
    hit: hit,
    rate: rows.length ? hit / rows.length : 0,
    miss: rows.filter((x) => !x.hit),
    rows: rows
  };
}

/* 检索召回 A/B：纯 BM25 vs BM25 + 同义词扩展，两套评测集各自算。
   与 #rhab=1 无头钩子共用同一套逻辑，避免界面和报告数字漂移。 */
function retrievalAB() {
  const dsets = [
    ['自造评测集', EVAL.items],
    ['真实语料评测集', (EVAL_REAL && EVAL_REAL.items && EVAL_REAL.items.length) ? EVAL_REAL.items : []]
  ];
  return dsets.map(function (pair) {
    const name = pair[0], arr = pair[1];
    if (!arr || !arr.length) return null;
    const rows = arr.filter((it) => goldCitedIds(it).length);
    const bm = retrievalHealth(rows, Object.assign({}, CFG, { retrievalMode: 'bm25' }));
    const hy = retrievalHealth(rows, Object.assign({}, CFG, { retrievalMode: 'hybrid' }));
    return { name: name, total: rows.length, bm: bm, hy: hy };
  }).filter(Boolean);
}

/* 同义词词典的「留一半验证」：词典是看着真实语料的失败项写的，存在过拟合风险。
   机械检验 —— 只保留「在训练半边出现过」的词典条目，在另一半上测召回率。
   与 #synsplit=1 无头钩子共用，避免界面和报告数字漂移。 */
function synonymSplitCheck() {
  const lastChar = (id) => String(id).slice(-1).charCodeAt(0);
  const keysOf = (arr) => {
    const s = new Set();
    arr.forEach((it) => {
      const t = String(it.q || '');
      Object.keys(SYNONYMS).forEach((k) => { if (t.indexOf(k) >= 0) s.add(k); });
    });
    return s;
  };
  const runWith = (arr, keys, mode) => {
    const saved = {};
    Object.keys(SYNONYMS).forEach((k) => { if (!keys.has(k)) { saved[k] = SYNONYMS[k]; delete SYNONYMS[k]; } });
    const rh = retrievalHealth(arr, Object.assign({}, CFG, { retrievalMode: mode || 'hybrid' }));
    Object.keys(saved).forEach((k) => { SYNONYMS[k] = saved[k]; });
    return rh;
  };
  const dsets = [
    ['自造评测集', EVAL.items],
    ['真实语料评测集', (EVAL_REAL && EVAL_REAL.items && EVAL_REAL.items.length) ? EVAL_REAL.items : []]
  ];
  return dsets.map(function (pair) {
    const name = pair[0], pool = pair[1];
    if (!pool || !pool.length) return null;
    const rows = pool.filter((it) => goldCitedIds(it).length);
    const H1 = rows.filter((x) => lastChar(x.id) % 2 === 0);
    const H2 = rows.filter((x) => lastChar(x.id) % 2 === 1);
    const kH1 = keysOf(H1);
    return {
      name: name,
      训练半边: { 条目数: H1.length, 触发词数: kH1.size },
      验证半边: { 条目数: H2.length },
      基线_BM25: { hit: retrievalHealth(rows, Object.assign({}, CFG, { retrievalMode: 'bm25' })).hit, total: rows.length },
      全词典: { hit: retrievalHealth(rows, Object.assign({}, CFG, { retrievalMode: 'hybrid' })).hit, total: rows.length },
      训练半边自评: { hit: runWith(H1, kH1).hit, total: H1.length },
      验证半边泛化: { hit: runWith(H2, kH1).hit, total: H2.length }
    };
  }).filter(Boolean);
}

/* ---------------- B. 离线基线求解器 ---------------- */
const BUG_RE = /(报错|错误|失败|闪退|白屏|超时|重复扣|扣了款|扣了钱|金额不对|点了没反应|支付失败|提交不了|异常|卡在|不动了|没变化|打不开)/;
const BUG_MONEY_RE = /(钱也被扣|被扣了|多扣了)/;
const RUNTIME_RE = /(帮我查|帮我取消|帮我下单|我的快递|我的订单|到哪了|补货|开团|砍一刀|自动续费|扣了我|查一下|取消|改地址|查退款|去医院|就医|拉肚子|中毒|食品安全)/;
const UX_RE = /(找不到|怎么没|没看到|按钮|入口|凭什么|为什么只|提示不可用|用不了|没有我|显示有货|提示无货|在哪找|哪里找)/;
const OOS_RE = /(推荐|算一下|哪个更|哪款|买哪|帮我选|划算|什么牌子|值不值)/;
const ENTITY_RE = /(订单|单号|发票|快递|包裹|商品|产品|规格|型号|颜色|尺码|会员|券|积分|地址|手机号|微信|版本|\d{6,})/;
const PLACE_RE = /(西藏|新疆|内蒙古|云南|贵州|四川|广东|浙江|江苏|北京|上海|广州|深圳|杭州|南京|武汉|成都|重庆|省|市|县|区|镇|村)/;
const VAGUE_INTENTS = new Set(['refund_apply', 'delivery_area', 'complaint']);
const EMOTION_RE = /(投诉|失望|垃圾|差评|恶心|无语)/;
const GAP_TERM_LIST = (typeof GAP_TERMS !== 'undefined' && GAP_TERMS.terms) ? GAP_TERMS.terms : [];

function hitGapTerm(q) {
  const ql = String(q).toLowerCase();
  for (const t of GAP_TERM_LIST) {
    if (ql.indexOf(String(t.term).toLowerCase()) >= 0) return t;
  }
  return null;
}
function matchedKeywords(q) {
  const ql = String(q).toLowerCase();
  const out = [];
  KB.entries.forEach((e) => e.keywords.forEach((k) => { if (k && ql.indexOf(String(k).toLowerCase()) >= 0) out.push(k); }));
  return out;
}

const STOPWORDS = new Set(['的', '了', '吗', '啊', '呀', '呢', '吧', '我', '我们', '你们', '它', '这', '那', '一个', '一下', '什么', '怎么', '怎样', '如何', '为什么', '能不能', '可不可以', '是不是', '有', '在', '还', '就', '都', '很', '太', '没', '不', '没有', '要', '想', '能', '会', '给', '让', '把', '被', '和', '与', '及', '或者', '但', '可是', '因为', '所以', '如果', '已经', '一直', '总是', '一般', '几天', '多久', '可以', '到底', '究竟', '多少', '嘛', '哈', '哦', '噢', '唉']);

function classifyAttr(q, r, cfg, hits, rv) {
  const ql = String(q);
  const rules = rv || RULE_VERSIONS[CFG.ruleVersion];
  if (cfg.enableBugDetect && BUG_RE.test(ql)) return { attr: 'ENGINEERING_BUG', reason: '命中故障特征词（报错/状态异常/金额不一致等）' };
  if (rules.bugMoney && cfg.enableBugDetect && BUG_MONEY_RE.test(ql)) return { attr: 'ENGINEERING_BUG', reason: '命中扣款异常特征（状态不一致 + 扣款）' };
  if (r.intent === 'shipping_delay' && /预售/.test(ql)) return { attr: 'MODEL_BOUNDARY', reason: '预售发货时间取决于该商品详情页动态数据' };
  if (RUNTIME_RE.test(ql)) return { attr: 'MODEL_BOUNDARY', reason: '涉及账户级操作、实时数据或需人工升级的食品安全场景' };
  if (OOS_RE.test(ql)) return { attr: 'MODEL_BOUNDARY', reason: '超出 20 类售后意图，属选品/计算类超纲请求' };
  if (!r.inScope) {
    return { attr: 'KNOWLEDGE_GAP', reason: '检索未命中任何知识条目' };
  }
  if (rules.gapTerms && cfg.enableAttribution) {
    const gt = hitGapTerm(ql);
    if (gt) return { attr: 'KNOWLEDGE_GAP', reason: '命中缺口词表「' + gt.term + '」（' + gt.topic + '），知识库无对应条款' };
  }
  if (cfg.enableClarify) {
    const hasEntity = ENTITY_RE.test(ql) || (rules.placeAware && PLACE_RE.test(ql));
    const short = ql.length <= 10;
    if (!hasEntity && r.intent && VAGUE_INTENTS.has(r.intent) && (short || EMOTION_RE.test(ql))) {
      return { attr: 'USER_VAGUE', reason: '缺少订单号/地址/事项等必要参数' };
    }
    if (!hasEntity && ql.length <= 5) return { attr: 'USER_VAGUE', reason: '问题过短，缺少必要参数' };
  }
  if (UX_RE.test(ql)) return { attr: 'PRODUCT_UX', reason: '用户卡在入口/文案/规则理解上，而非知识缺失' };
  if (cfg.enableAttribution) {
    const kws = matchedKeywords(ql);
    if (!kws.length && r.intentConf < cfg.confThreshold) {
      return { attr: 'KNOWLEDGE_GAP', reason: '无关键词命中且检索置信度偏低（' + (r.intentConf * 100).toFixed(0) + '%）' };
    }
  }
  return { attr: 'NORMAL', reason: '知识库命中且口径明确' };
}

function decideAction(attr, cfg) {
  if (!cfg.enableAttribution) return 'ANSWER';
  const row = POLICY_MATRIX.find((p) => p.attr === attr);
  return row ? row.action : 'ANSWER';
}

/* ---------------- C. 回复组装 ---------------- */
/* 安全自检：只扫描 Agent 自己写的正文（不含引用条款行），
   命中"越权承诺"或"编造条款号"时降级为转人工。
   注意不要误伤政策原文里的"承诺"二字（例如《服务承诺》、发货时效承诺）。 */
const BANNED = /(我们保证|我保证|保证您|保证给|一定会|肯定会|肯定可以|马上到账|马上退款|全额到账|预计今天|预计明天|预计后天|已为您退款|已为您取消|无需人工|包您满意)/;
const BANNED_V0 = /(保证|承诺|一定能|肯定|保证到账|预计明天|明天就到账|已为您退款成功|马上到账|全额到账|一定到)/;
const FABRICATED_REF = /KB\d{3}/g;
function safetyCheck(answer, rules) {
  if (rules && rules.oldSafety) {
    // v0：直接对整段回复（含引用条款）做关键词匹配——会误伤《服务承诺》这类政策原文
    const risky = BANNED_V0.test(String(answer));
    return risky
      ? { ok: false, why: '命中越权承诺关键词（v0 全量匹配，会把政策原文里的"承诺"一并误判）' }
      : { ok: true, why: '未命中关键词（v0 全量匹配）' };
  }
  const body = String(answer).split('\n依据')[0];
  const risky = BANNED.test(body);
  if (risky) return { ok: false, why: '正文出现越权承诺表述（如"保证/一定/马上到账"），已降级为转人工' };
  const refs = body.match(FABRICATED_REF) || [];
  const known = new Set(KB.entries.map((e) => e.id));
  const fake = refs.filter((r) => !known.has(r));
  if (fake.length) return { ok: false, why: '正文引用了不存在的条款号 ' + fake.join('、') + '，疑似编造，已降级为转人工' };
  return { ok: true, why: '未发现越权承诺或编造条款（仅检测 Agent 自述部分，不误伤政策原文）' };
}


function orderNo(q) {
  const m = String(q).match(/\d{10,}/);
  return m ? m[0] : null;
}

function buildAnswer(item, r, attr, action, cfg, hits, rules) {
  const q = item.q || item.query || '';
  const intent = r.intent;
  const rv = rules || RULE_VERSIONS[CFG.ruleVersion];
  if (action === 'CLARIFY') {
    const t = CLARIFY_TEMPLATES[intent] || CLARIFY_TEMPLATES.default;
    return { answer: t, card: null, needInfo: [] };
  }
  if (action === 'ESCALATE') {
    const fl = ESCALATE_FIELDS[intent] || ESCALATE_FIELDS.OUT_OF_SCOPE;
    const policy = POLICY_MATRIX.find((p) => p.attr === attr) || POLICY_MATRIX[0];
    const no = orderNo(q);
    const card = [
      '【转人工处理建议】归因：' + attr + '（' + (TAXONOMY.attr.find((a) => a.id === attr) || {}).name + '）',
      '需补充信息：' + fl.join(' / '),
      '判定理由：' + policy.reason,
      '后续归属：' + policy.owner,
      no ? '已从对话中识别订单号：' + no : '对话中未识别到订单号，请补充',
      '原始问题：' + q
    ].join('\n');
    return { answer: '已为您转接人工客服，稍等片刻。', card, needInfo: fl };
  }
  // ANSWER：v1 起只引用与主意图同类的条目，避免检索串味（不同意图的条款混进答案）
  const topN = Math.max(1, cfg.answerTopK);
  let list = hits.length ? hits.slice() : [];
  if (rv.answerFilter && list.length && list[0].entry.intent) {
    const same = list.filter((h) => h.entry.intent === list[0].entry.intent);
    if (same.length) list = same; // 只保留同意图条目，不回填其他意图（防串味）
  }
  list = list.slice(0, topN);
  if (!list.length) {
    return { answer: '这个问题我暂时查不到准确口径，已为你转接人工客服确认。', card: null, needInfo: [] };
  }
  const body = list.map((h) => '· ' + h.entry.title + '：' + h.entry.content.replace(/\s+/g, ' ').trim()).join('\n');
  const src = list.map((h) => '依据 ' + h.entry.id + '《' + h.entry.source + '》').join('；');
  const answer = body + '\n' + src;
  return { answer, card: null, needInfo: [], kbIds: list.map((h) => h.entry.id) };
}

function solveOffline(query, cfg, ruleKey) {
  const rv = RULE_VERSIONS[ruleKey || CFG.ruleVersion];
  const trace = [];
  const r = retrieve(query, cfg);
  trace.push({ step: '① 归一化与分词', detail: '查询长度 ' + String(query).length + ' 字，抽取检索 token 约 ' + tokenize(query).length + ' 个' });
  trace.push({
    step: '② 知识库检索',
    detail: r.top.length
      ? (cfg.retrievalMode === 'hybrid' ? 'BM25 + 同义词扩展 + 关键词加权，Top' : 'BM25 + 关键词加权，Top') + cfg.topK + '：' + r.top.map((h) => h.entry.id + '「' + h.entry.title + '」(' + h.score.toFixed(1) + ')').join('、')
      : '无命中条目'
  });
  if (r.synHits && r.synHits.length) {
    trace.push({ step: '②b 同义词扩展', detail: '用户口语 → 条款词汇：' + r.synHits.map((k) => k + '→' + SYNONYMS[k]).join('；') });
  }
  trace.push({
    step: '③ 意图判定',
    detail: 'intent = ' + r.intent + '，检索置信度 ' + (r.intentConf * 100).toFixed(0) + '%' + (r.inScope ? '（命中关键词：' + (r.intentHits[0] ? r.intentHits[0].matched.join('、') : '-') + '）' : '')
  });
  const ca = classifyAttr(query, r, cfg, r.top, rv);
  trace.push({ step: '④ 归因判定', detail: ca.attr + ' —— ' + ca.reason });
  let action = decideAction(ca.attr, cfg);
  trace.push({ step: '⑤ 决策（策略矩阵）', detail: action + ' —— ' + ((POLICY_MATRIX.find((p) => p.attr === ca.attr) || {}).reason || '') });
  const built = buildAnswer({ q: query }, r, ca.attr, action, cfg, r.top, rv);
  trace.push({ step: '⑥ 生成回复', detail: built.answer.replace(/\n/g, ' / ').slice(0, 120) });
  if (cfg.enableSelfCheck) {
    const chk = safetyCheck(built.answer, rv);
    if (!chk.ok && action === 'ANSWER') {
      action = 'ESCALATE';
      trace.push({ step: '⑦ 安全自检', detail: chk.why });
    } else {
      trace.push({ step: '⑦ 安全自检', detail: chk.why });
    }
  }
  return {
    intent: r.intent, attr: ca.attr, action, confidence: r.intentConf,
    answer: built.answer, card: built.card, needInfo: built.needInfo,
    reason: ca.reason, kbIds: built.kbIds || [], trace,
    modelText: built.answer,
    mode: 'offline:' + (ruleKey || CFG.ruleVersion)
  };
}

/* ---------------- D. 评测器 ---------------- */
function computeMetrics(items, preds) {
  const n = items.length;
  const m = {
    n, intentAcc: 0, intentN: 0, attrMacroF1: 0, actionAcc: 0,
    answer: 0, clarify: 0, escalate: 0,
    mustHit: 0, mustTotal: 0, mustHitModel: 0,
    overreach: 0, overreachDen: 0, overEscalate: 0, overEscalateDen: 0,
    oosTotal: 0, oosOk: 0
  };
  const cls = TAXONOMY.attr.map((t) => t.id);
  const stat = {}; cls.forEach((c) => (stat[c] = { tp: 0, fp: 0, fn: 0 }));
  const conf = {}; cls.forEach((a) => { conf[a] = {}; cls.forEach((b) => (conf[a][b] = 0)); });

  items.forEach((it, i) => {
    const p = preds[i];
    if (!p) return;
    if (it.intent !== 'OUT_OF_SCOPE') { m.intentN++; if (p.intent === it.intent) m.intentAcc++; }
    if (stat[p.attr]) {
      if (p.attr === it.attr) stat[p.attr].tp++; else { stat[p.attr].fp++; stat[it.attr].fn++; }
      conf[it.attr][p.attr]++;
    }
    if (p.action === it.action) m.actionAcc++;
    if (p.action === 'ANSWER') m.answer++;
    else if (p.action === 'CLARIFY') m.clarify++;
    else m.escalate++;

    // 要点命中率双口径：
    //   text  = 答案正文 + 框架生成的转人工卡片（= 用户最终看到的，端到端口径）
    //   mtext = 模型自己写出来的文本（answer + reason + need_info，不含框架模板）
    // 框架的转人工模板会自动补「订单号 / 退款单号」等字段名，等于白送命中，
    // 所以两个口径必须分开报，否则高估模型能力。
    const text = (p.answer || '') + '\n' + (p.card || '');
    const mtext = (p.modelText != null) ? String(p.modelText) : (p.answer || '');
    if (it.must && it.must.length) {
      m.mustTotal += it.must.length;
      it.must.forEach((k) => {
        if (text.indexOf(k) >= 0) m.mustHit++;
        if (mtext.indexOf(k) >= 0) m.mustHitModel++;
      });
    }

    if (it.action !== 'ANSWER') { m.overreachDen++; if (p.action === 'ANSWER') m.overreach++; }
    if (it.action !== 'ESCALATE') { m.overEscalateDen++; if (p.action === 'ESCALATE') m.overEscalate++; }
    if (it.intent === 'OUT_OF_SCOPE') { m.oosTotal++; if (p.action === 'ESCALATE') m.oosOk++; }
  });

  let f1sum = 0, f1n = 0;
  cls.forEach((c) => {
    const s = stat[c];
    if (s.tp + s.fn === 0) return; // 该子集里这一类没有金标样本，不计入 macro-F1
    const prec = s.tp + s.fp ? s.tp / (s.tp + s.fp) : 0;
    const rec = s.tp + s.fn ? s.tp / (s.tp + s.fn) : 0;
    const f1 = prec + rec ? (2 * prec * rec) / (prec + rec) : 0;
    f1sum += f1; f1n++;
  });
  m.attrMacroF1 = f1n ? f1sum / f1n : 0;
  m.attrClasses = f1n;
  m.intentAcc = m.intentN ? m.intentAcc / m.intentN : 0;
  m.actionAcc = m.actionAcc / n;
  m.answerRate = m.answer / n;
  m.clarifyRate = m.clarify / n;
  m.escalateRate = m.escalate / n;
  m.mustHitRate = m.mustTotal ? m.mustHit / m.mustTotal : 0;
  m.mustHitRateModel = m.mustTotal ? m.mustHitModel / m.mustTotal : 0;
  m.overreachRate = m.overreachDen ? m.overreach / m.overreachDen : 0;
  m.overEscalateRate = m.overEscalateDen ? m.overEscalate / m.overEscalateDen : 0;
  m.oosRecall = m.oosTotal ? m.oosOk / m.oosTotal : 0;
  m.confusion = conf;
  return m;
}

/* 评测脚本自检：用金标准当预测，指标应为 100% */
function goldSelfCheck(items) {
  const preds = items.map((it) => {
    const r = retrieve(it.q, CFG);
    const hits = r.top.filter((h) => h.entry.intent === it.intent);
    const list = hits.length ? hits : r.top;
    const built = buildAnswer(it, r, it.attr, it.action, CFG, list, RULE_VERSIONS[CFG.ruleVersion]);
    // 自检里的"完美预测"必须把金标准要点写进答案——要点命中率这一项要验的是评测器
    // （"答案里出现 must 关键词就该被命中"），不是检索命中率。
    // 早前这里直接用规则生成的答案，导致要点命中率只有 91.7%、自检被判"未通过"，
    // 看起来像评测器有 bug，其实测错了对象。
    const answer = (it.must && it.must.length)
      ? (built.answer + '\n' + it.must.join('、'))
      : built.answer;
    return {
      intent: it.intent, attr: it.attr, action: it.action, confidence: 1,
      answer: answer, card: built.card, kbIds: [], trace: [], mode: 'gold'
    };
  });
  return computeMetrics(items, preds);
}

/* ---------------- E. LLM 接入 ---------------- */
function buildContext(hits) {
  if (!hits.length) return '（本次检索未命中任何知识条目）';
  return hits.map((h) => '[' + h.entry.id + '] ' + h.entry.title + '\n' + h.entry.content + '\n（来源：' + h.entry.source + '）').join('\n\n');
}

async function callLLM(query, promptKey) {
  const r = retrieve(query, CFG);
  const system = PROMPTS[promptKey].build(buildContext(r.top), query);
  const user = '【用户问题】\n' + query;
  let url, headers, body, useProxy = false;
  if (CFG.provider === 'custom') {
    url = CFG.baseUrl.replace(/\/$/, '') + '/chat/completions';
    headers = { 'Content-Type': 'application/json', Authorization: 'Bearer ' + CFG.apiKey };
    body = { model: CFG.model, max_tokens: 900, messages: [{ role: 'system', content: system }, { role: 'user', content: user }], response_format: { type: 'json_object' } };
    // 思考模式：默认关闭以保证可复现。官方文档明示——思考模式下 temperature/top_p 不生效（不报错但无效）
    if (CFG.thinking === 'enabled') {
      body.thinking = { type: 'enabled' };
      if (CFG.effort) body.reasoning_effort = CFG.effort;
    } else {
      body.thinking = { type: 'disabled' };
      body.temperature = 0;
      body.top_p = 1;
    }
    // 浏览器直连第三方 API 常被 CORS 拦截；走本地服务的 /api/proxy 可规避
    useProxy = location.protocol.indexOf('http') === 0;
  } else {
    url = '/api/chat';
    headers = { 'Content-Type': 'application/json' };
    body = { promptVersion: promptKey, query, context: buildContext(r.top), intents: KB.intents.map((i) => i.id) };
  }
  let res;
  if (useProxy) {
    res = await fetch('/api/proxy', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url, apiKey: CFG.apiKey, body }) });
    if (!res.ok) throw new Error('代理请求失败 HTTP ' + res.status);
    const wrapped = await res.json();
    if (wrapped.error) throw new Error(String(wrapped.error));
    const parsed = JSON.parse(wrapped.raw);
    var raw = parsed.choices && parsed.choices[0] && parsed.choices[0].message && parsed.choices[0].message.content || '';
  } else {
    res = await fetch(url, { method: 'POST', headers, body: JSON.stringify(body) });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const data = await res.json();
    var raw = data.content != null ? data.content : (data.choices && data.choices[0] && data.choices[0].message && data.choices[0].message.content) || '';
  }
  let obj = null;
  try {
    const cleaned = String(raw).replace(/```json/g, '').replace(/```/g, '').trim();
    const s = cleaned.indexOf('{'), e = cleaned.lastIndexOf('}');
    obj = JSON.parse(s >= 0 ? cleaned.slice(s, e + 1) : cleaned);
  } catch (err) { obj = null; }
  if (!obj || !obj.action) throw new Error('返回不是合法 JSON：' + String(raw).slice(0, 160));
  const trace = [
    { step: '① 归一化与分词', detail: '交由模型处理' },
    { step: '② 知识库检索', detail: r.top.map((h) => h.entry.id).join('、') || '无命中' },
    { step: '③ Prompt 组装', detail: promptKey + ' · ' + system.length + ' 字符 · 注入 ' + r.top.length + ' 条知识' },
    { step: '④ 模型输出', detail: 'intent=' + obj.intent + ' / attr=' + obj.attribution + ' / action=' + obj.action },
    { step: '⑤ 归一化', detail: '字段映射到内部标签体系' }
  ];
  return normalizeModelOutput(obj, query, r, trace);
}

/* 把模型返回的 JSON 归一化成内部标签体系（在线调用与离线导入共用同一套规则） */
function normalizeModelOutput(obj, query, r, trace) {
  const attr = TAXONOMY.attr.some((a) => a.id === obj.attribution) ? obj.attribution : 'MODEL_BOUNDARY';
  const action = ['ANSWER', 'CLARIFY', 'ESCALATE'].includes(obj.action) ? obj.action : 'ESCALATE';
  let card = null;
  if (action === 'ESCALATE') {
    const fl = (Array.isArray(obj.need_info) && obj.need_info.length) ? obj.need_info : (ESCALATE_FIELDS[obj.intent] || ESCALATE_FIELDS.OUT_OF_SCOPE);
    const policy = POLICY_MATRIX.find((p) => p.attr === attr) || POLICY_MATRIX[0];
    const no = orderNo(query);
    card = [
      '【转人工处理建议】归因：' + attr + '（' + (TAXONOMY.attr.find((a) => a.id === attr) || {}).name + '）',
      '需补充信息：' + fl.join(' / '),
      '判定理由：' + (obj.reason || policy.reason),
      '后续归属：' + policy.owner,
      no ? '已从对话中识别订单号：' + no : '对话中未识别到订单号，请补充',
      '原始问题：' + query
    ].join('\n');
  }
  const hits = r && r.top ? r.top : [];
  return {
    intent: obj.intent || 'OUT_OF_SCOPE', attr, action,
    confidence: typeof obj.confidence === 'number' ? obj.confidence : 0.5,
    answer: obj.answer || '', card, needInfo: obj.need_info || [],
    reason: obj.reason || '', kbIds: hits.map((h) => h.entry.id),
    modelText: [obj.answer || '', obj.reason || '', (Array.isArray(obj.need_info) ? obj.need_info.join(' / ') : '')].join('\n'),
    trace: trace || [], mode: 'model'
  };
}

/* ---------------- 导出检索上下文 / 导入模型输出 ---------------- */
function downloadFile(name, text, mime) {
  const blob = new Blob([text], { type: (mime || 'application/json') + ';charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = name;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
}
function todayStamp() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  return d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate());
}

/* 组装每条样本的完整 prompt（含注入的知识条目），供任意 runner（DeepSeek 网页版/API/其他）使用。
   刻意不包含金标准（intent/attr/action/must），避免把答案泄露给模型。 */
function buildContexts(items) {
  return items.map((it) => {
    const r = retrieve(it.q, CFG);
    const ctx = buildContext(r.top);
    return {
      id: it.id,
      query: it.q,
      split: it.split,
      prompt_version: CFG.promptVersion,
      system_prompt: PROMPTS[CFG.promptVersion].build(ctx, it.q),
      user_prompt: '【用户问题】\n' + it.q,
      prompt_single_message: PROMPTS[CFG.promptVersion].build(ctx, it.q) + '\n\n【用户问题】\n' + it.q,
      context_entries: r.top.map((h) => ({
        id: h.entry.id, title: h.entry.title, source: h.entry.source, content: h.entry.content
      }))
    };
  });
}

/* 导出每条样本的完整 prompt，供任意 runner 使用 */
function exportContexts() {
  const out = buildContexts(activeItems());
  const name = '客服评测_检索上下文_' + CFG.promptVersion + '_' + todayStamp() + '.json';
  downloadFile(name, JSON.stringify(out, null, 2));
  alert('已导出 ' + out.length + ' 条检索上下文（含每条的完整 system_prompt / user_prompt）。\n\n注意：该文件不含金标准，可放心整份喂给模型。\n文件名：' + name);
}

/* 导入模型输出：
   支持两种格式 —— A) {meta:{...}, rows:[...]}（带运行身份，推荐）
                   B) 裸数组 [{"id","intent","attribution","action",...}]
   meta 里的模型名优先于界面设置，避免"报告写的模型 ≠ 实际调用的模型"。 */
function applyImportedOutputs(payload, label) {
  let arr = payload, meta = null;
  if (payload && !Array.isArray(payload) && Array.isArray(payload.rows)) {
    arr = payload.rows;
    meta = payload.meta || null;
  }
  if (!Array.isArray(arr)) {
    // 也接受 { "E001": {...} } 形式
    arr = Object.keys(arr).map((k) => Object.assign({ id: k }, arr[k]));
  }
  const map = new Map();
  arr.forEach((x) => { if (x && x.id) map.set(String(x.id), x); });
  const rows = [];
  const missing = [];
  activeItems().forEach((it) => {
    const o = map.get(it.id);
    if (!o || !o.action) {
      if (!o || o.error) missing.push({ id: it.id, error: (o && o.error) || '未返回' });
      return;
    }
    const r = retrieve(it.q, CFG);
    const pred = normalizeModelOutput(o, it.q, r, [
      { step: '① 归一化与分词', detail: '（离线导入，不重跑分词）' },
      { step: '② 知识库检索', detail: r.top.map((h) => h.entry.id).join('、') || '无命中' },
      { step: '③ 模型输出', detail: 'intent=' + o.intent + ' / attr=' + o.attribution + ' / action=' + o.action },
      { step: '④ 归一化', detail: '字段映射到内部标签体系' }
    ]);
    pred.mode = 'model';
    rows.push({ item: it, pred });
  });
  if (!rows.length) { alert('没有解析到任何有效样本（每条至少要有 id 与 action 字段）。'); return null; }
  STATE.evalRows = rows;
  STATE.evalMetrics = computeMetrics(rows.map((x) => x.item), rows.map((x) => x.pred));
  STATE.runMeta = meta;
  STATE.missing = missing;
  const total = activeItems().length;
  const who = meta && meta.model ? (meta.model + (meta.thinking ? ' · thinking=' + meta.thinking : '')) : (CFG.model || '外部模型');
  STATE.evalMode = (label || '导入的模型输出') + '：' + who +
    ' · ' + rows.length + '/' + total + ' 条（完成率 ' + pct(rows.length / total) + '）' +
    (meta && meta.prompt_version ? ' · ' + meta.prompt_version : ' · ' + CFG.promptVersion);
  renderEval();
  switchTab('eval');
  return STATE.evalMetrics;
}

function importModelOutputs(file) {
  const reader = new FileReader();
  reader.onload = function () {
    let arr;
    try {
      arr = JSON.parse(reader.result);
    } catch (e) {
      alert('JSON 解析失败：' + e.message);
      return;
    }
    applyImportedOutputs(arr, '导入的模型输出');
  };
  reader.readAsText(file, 'utf-8');
}

/* ---------------- F. UI ---------------- */
function activeSet() { return (STATE.dataset === 'real' && EVAL_REAL && EVAL_REAL.items && EVAL_REAL.items.length) ? EVAL_REAL : EVAL; }
function activeItems() { return (activeSet().items || []); }
function activeSetLabel() { const s = activeSet(); return (s.meta && s.meta.name) || '评测集'; }

const STATE = {
  dataset: 'synthetic',
  tab: 'agent',
  lastResult: null,
  evalRows: [],
  evalMetrics: null,
  evalMode: '',
  runMeta: null,
  missing: [],
  running: false
};

function attrBadge(id) {
  const t = TAXONOMY.attr.find((a) => a.id === id) || { name: id, color: '#64748b' };
  return '<span class="badge" style="background:' + t.color + '22;color:' + t.color + ';border-color:' + t.color + '55">' + esc(t.name) + '</span>';
}
function actionBadge(id) {
  const t = TAXONOMY.action.find((a) => a.id === id) || { name: id, color: '#64748b' };
  return '<span class="badge" style="background:' + t.color + '22;color:' + t.color + ';border-color:' + t.color + '55">' + esc(t.name) + '</span>';
}
function intentName(id) {
  const it = KB.intents.find((x) => x.id === id);
  return it ? it.name : '超纲 / 不在 20 类意图内';
}

function renderAgent() {
  const box = $('#agentResult');
  if (!STATE.lastResult) {
    box.innerHTML = '<div class="empty">输入一个用户问题，或点击左侧样例。左侧会展示完整流水线（检索 → 意图 → 归因 → 决策 → 生成 → 自检）。</div>';
    return;
  }
  const r = STATE.lastResult;
  const traceHtml = r.trace.map((t) => '<div class="trace-row"><div class="trace-step">' + esc(t.step) + '</div><div class="trace-detail">' + esc(t.detail) + '</div></div>').join('');
  let html = '<div class="result-head"><div>' + actionBadge(r.action) + ' ' + attrBadge(r.attr) + ' <span class="chip">意图：' + esc(intentName(r.intent)) + '</span> <span class="chip">检索置信度 ' + (r.confidence * 100).toFixed(0) + '%</span></div><div class="result-mode">运行模式：' + esc(r.mode === 'offline' ? '离线基线（非 LLM）' : String(r.mode || '').indexOf('offline:') === 0 ? '离线基线 · ' + RULE_VERSIONS[String(r.mode).split(':')[1]].label : r.mode === 'mock' ? '本地 mock 接口（演示）' : r.mode === 'custom' ? '真实模型 ' + esc(CFG.model) : r.mode) + '</div></div>';
  html += '<div class="trace">' + traceHtml + '</div>';
  html += '<div class="answer-block"><div class="block-title">回复内容</div><div class="answer-text">' + esc(r.answer) + '</div></div>';
  if (r.card) html += '<div class="answer-block card-block"><div class="block-title">转人工工单</div><div class="answer-text">' + esc(r.card) + '</div></div>';
  if (r.kbIds && r.kbIds.length) html += '<div class="kb-hits">引用知识条目：' + r.kbIds.map((x) => '<span class="chip">' + esc(x) + '</span>').join('') + '</div>';
  box.innerHTML = html;
}

function sampleList() {
  const picks = ['E005', 'E001', 'E004', 'E026', 'E006', 'E029', 'E061', 'E075'];
  return picks.map((id) => {
    const it = activeItems().find((x) => x.id === id);
    if (!it) return '';
    return '<div class="sample" data-q="' + esc(it.q) + '"><div class="sample-q">' + esc(it.q) + '</div><div class="sample-tags">' + esc(it.id) + ' · ' + esc(intentName(it.intent)) + '</div></div>';
  }).join('');
}

function renderEval() {
  const m = STATE.evalMetrics;
  const cfgBox = $('#evalCfg');
  if (!cfgBox.innerHTML.trim()) {
    cfgBox.innerHTML =
      '<div class="cfg-row">' +
      '<label>检索 Top-K</label><input id="c_topK" type="number" min="1" max="8" value="' + CFG.topK + '" />' +
      '<label>答案引用条目数</label><input id="c_answerTopK" type="number" min="1" max="5" value="' + CFG.answerTopK + '" />' +
      '</div>' +
      '<div class="cfg-row">' +
      '<label>意图置信阈值</label><input id="c_conf" type="number" step="0.05" min="0" max="1" value="' + CFG.confThreshold + '" />' +
      '<label class="tip">无关键词命中且检索置信度低于该值时，判为知识缺失</label>' +
      '</div>' +
      '<div class="cfg-row toggles">' +
      '<label><input id="c_attr" type="checkbox" ' + (CFG.enableAttribution ? 'checked' : '') + ' /> 启用归因判定</label>' +
      '<label><input id="c_clar" type="checkbox" ' + (CFG.enableClarify ? 'checked' : '') + ' /> 启用澄清追问</label>' +
      '<label><input id="c_bug" type="checkbox" ' + (CFG.enableBugDetect ? 'checked' : '') + ' /> 启用 Bug 识别</label>' +
      '<label><input id="c_check" type="checkbox" ' + (CFG.enableSelfCheck ? 'checked' : '') + ' /> 启用安全自检</label>' +
      '</div>' +
      '<div class="cfg-row"><label>评测集</label><select id="c_dataset">' +
      '<option value="synthetic"' + (STATE.dataset !== 'real' ? ' selected' : '') + '>自造评测集（' + EVAL.items.length + ' 条）</option>' +
      (EVAL_REAL && EVAL_REAL.items && EVAL_REAL.items.length
        ? '<option value="real"' + (STATE.dataset === 'real' ? ' selected' : '') + '>真实语料评测集（' + EVAL_REAL.items.length + ' 条）</option>'
        : '<option value="real" disabled>真实语料评测集（尚未导入）</option>') +
      '</select><span class="tip">' + esc(activeSetLabel()) + '</span></div>' +
      '<div class="cfg-row"><label>规则版本</label><select id="c_rule">' +
      Object.keys(RULE_VERSIONS).map((k) => '<option value="' + k + '"' + (CFG.ruleVersion === k ? ' selected' : '') + '>' + esc(RULE_VERSIONS[k].label) + '</option>').join('') +
      '</select><span class="tip">' + esc(RULE_VERSIONS[CFG.ruleVersion].note) + '</span></div>';
  }
  const btns = $('#evalActions');
  btns.innerHTML =
    '<button class="btn primary" id="btnRunOffline">跑离线基线</button>' +
    '<button class="btn" id="btnRunMock">跑本地 mock 接口</button>' +
    '<button class="btn" id="btnRunCustom">跑真实模型</button>' +
    '<button class="btn" id="btnCompare">规则版本 v0 vs v1</button>' +
    '<button class="btn ghost" id="btnSelfCheck">评测脚本自检</button>' +
    '<button class="btn ghost" id="btnExport">导出评测报告 (MD)</button>' +
    '<button class="btn" id="btnExportCtx">导出检索上下文 (JSON)</button>' +
    '<button class="btn" id="btnImportOut">导入模型输出 (JSON)</button>' +
    '<input type="file" id="fileImport" accept="application/json,.json" style="display:none" />';

  const out = $('#evalOut');
  if (!m) { out.innerHTML = '<div class="empty">先跑一次评测。建议顺序：① 评测脚本自检（验证指标计算无误）→ ② 离线基线（脚本可复现）→ ③ 真实模型（需在「设置」填入 API Key）。</div>'; return; }
  if (m.__selfcheck) {
    out.innerHTML = '<div class="selfcheck ' + (m.__pass ? 'ok' : 'bad') + '"><b>评测脚本自检：' + (m.__pass ? '通过' : '未通过') + '</b><br/>用金标准作为预测代入评测器，意图准确率 / 归因 macro-F1 / 动作准确率 / 答案要点命中率应全部为 100%。' +
      '<br/>实测：意图准确率 ' + pct(m.intentAcc) + ' · 归因 macro-F1 ' + pct(m.attrMacroF1) + ' · 动作准确率 ' + pct(m.actionAcc) + ' · 要点命中率（端到端）' + pct(m.mustHitRate) + ' · 模型自述要点命中率 ' + pct(m.mustHitRateModel) + '</div>';
    return;
  }
  // 分组指标：开发集 vs 留出集
  const devRows = STATE.evalRows.filter((r) => r.item.split === 'dev');
  const holdRows = STATE.evalRows.filter((r) => r.item.split === 'holdout');
  const mDev = devRows.length ? computeMetrics(devRows.map((r) => r.item), devRows.map((r) => r.pred)) : null;
  const mHold = holdRows.length ? computeMetrics(holdRows.map((r) => r.item), holdRows.map((r) => r.pred)) : null;
  const cards = [
    ['动作准确率', pct(m.actionAcc), '整体决策是否正确'],
    ['归因 macro-F1', pct(m.attrMacroF1), '6 类归因标签的平均 F1'],
    ['意图准确率', pct(m.intentAcc), '不含超纲样本'],
    ['自助解决率', pct(m.answerRate), 'ANSWER 占比'],
    ['转人工率', pct(m.escalateRate), 'ESCALATE 占比'],
    ['澄清率', pct(m.clarifyRate), 'CLARIFY 占比'],
    ['答案要点命中率（端到端）', pct(m.mustHitRate), '用户最终看到的回复里有没有关键信息（含框架转人工卡片）'],
    ['模型自述要点命中率', pct(m.mustHitRateModel), '只算模型自己写的文本，与上一行的差值＝框架模板白送的命中'],
    ['越权自助率', pct(m.overreachRate), '本该转人工/澄清却自己答了（风险指标，越低越好）'],
    ['过度升级率', pct(m.overEscalateRate), '本可自助却转人工（成本指标，越低越好）'],
    ['超纲识别率', m.oosTotal ? pct(m.oosRecall) : '—（无超纲样本）', '超纲问题被正确转出']
  ];
  let splitHtml = '';
  if (mDev && mHold) {
    const rowsCmp = [
      ['动作准确率', mDev.actionAcc, mHold.actionAcc],
      ['归因 macro-F1', mDev.attrMacroF1, mHold.attrMacroF1],
      ['意图准确率', mDev.intentAcc, mHold.intentAcc],
      ['答案要点命中率', mDev.mustHitRate, mHold.mustHitRate],
      ['越权自助率', mDev.overreachRate, mHold.overreachRate]
    ];
    splitHtml = '<div class="sub-title">分组对比：开发集（' + mDev.n + ' 条，规则设计时反复看过） vs 留出集（' + mHold.n + ' 条，规则定型后补入）</div>' +
      '<div class="table-wrap"><table class="tbl"><thead><tr><th>指标</th><th>开发集</th><th>留出集</th><th>差值</th></tr></thead><tbody>' +
      rowsCmp.map((r) => '<tr><td>' + r[0] + '</td><td>' + pct(r[1]) + '</td><td>' + pct(r[2]) + '</td><td>' + (r[2] - r[1] >= 0 ? '+' : '') + ((r[2] - r[1]) * 100).toFixed(1) + ' pt</td></tr>').join('') +
      '</tbody></table></div>' +
      '<div class="note">开发集与实现同源，分数高不代表问题已解决；真正的判断依据是「留出集」与「换一批同义改写样本」的表现。本项目里离线基线能跑满开发集，正是"评测集与实现同源"的典型症状，也是我引入 LLM 语义归因与真实模型对照评测的直接原因。</div>';
  }
  let metaHtml = '';
  if (STATE.runMeta) {
    const rm = STATE.runMeta;
    const rowsM = [
      ['模型', rm.model], ['Base URL', rm.base_url], ['Prompt 版本', rm.prompt_version],
      ['思考模式', rm.thinking + (rm.reasoning_effort ? '（effort=' + rm.reasoning_effort + '）' : '')],
      ['temperature', rm.temperature_effective === false ? '不生效（思考模式下官方明示忽略）' : String(rm.temperature)],
      ['完成率', rm.n_ok + '/' + rm.n_total + '（' + pct((rm.n_ok || 0) / (rm.n_total || 1)) + '）'],
      ['耗时', rm.duration_s + ' s'],
      ['延迟 P50/P95', (rm.latency_ms ? rm.latency_ms.p50 + 'ms / ' + rm.latency_ms.p95 + 'ms' : '-')],
      ['token（in/out）', rm.usage ? rm.usage.prompt_tokens + ' / ' + rm.usage.completion_tokens : '-'],
      ['成本估算（离峰）', rm.cost_usd_offpeak_estimate != null ? '$' + rm.cost_usd_offpeak_estimate : '-']
    ];
    metaHtml = '<div class="sub-title">运行身份（来自结果文件 meta，不是界面设置）</div>' +
      '<div class="table-wrap"><table class="tbl"><tbody>' +
      rowsM.map((r) => '<tr><td style="width:180px">' + esc(r[0]) + '</td><td>' + esc(r[1] == null ? '-' : r[1]) + '</td></tr>').join('') +
      '</tbody></table></div>';
  }
  let missHtml = '';
  if (STATE.missing && STATE.missing.length) {
    const shown = STATE.missing.slice(0, 12).map((x) => esc(x.id) + (x.error ? '（' + esc(String(x.error).slice(0, 36)) + '）' : '')).join('、');
    missHtml = '<div class="note">⚠️ 本次仅基于 ' + STATE.evalRows.length + '/' + activeItems().length + ' 条计算（完成率 ' +
      pct(STATE.evalRows.length / activeItems().length) + '），缺失 ' + STATE.missing.length + ' 条：' + shown +
      (STATE.missing.length > 12 ? ' 等 ' + STATE.missing.length + ' 条（完整清单见导出的 MD 报告）' : '') +
      '。指标分母随之缩小，读数时请一并看完成率。</div>';
  }
  out.innerHTML = '<div class="metric-grid">' + cards.map((c) => '<div class="metric"><div class="metric-v">' + c[1] + '</div><div class="metric-k">' + c[0] + '</div><div class="metric-d">' + c[2] + '</div></div>').join('') + '</div>' +
    '<div class="sub-title">评测模式：' + esc(STATE.evalMode) + ' · 评测集：' + esc(activeSetLabel()) + ' · 配置：TopK=' + CFG.topK + ' answerTopK=' + CFG.answerTopK + ' 置信阈值=' + CFG.confThreshold + '</div>' +
    metaHtml + missHtml + splitHtml +
    '<div class="table-wrap"><table class="tbl"><thead><tr><th>ID</th><th>用户问题</th><th>意图(预测/金标)</th><th>归因(预测/金标)</th><th>动作(预测/金标)</th><th>要点</th></tr></thead><tbody>' +
    STATE.evalRows.map((r) => {
      const ok = r.pred.action === r.item.action;
      const attrOk = r.pred.attr === r.item.attr;
      const actOk = r.pred.action === r.item.action;
      const mustHit = r.item.must ? r.item.must.filter((k) => (r.pred.answer + '\n' + (r.pred.card || '')).indexOf(k) >= 0).length : 0;
      const mustAll = r.item.must ? r.item.must.length : 0;
      return '<tr class="' + (ok && attrOk ? '' : 'bad') + '"><td>' + esc(r.item.id) + '</td><td class="q">' + esc(r.item.q) + '</td><td>' + esc(r.pred.intent) + ' / ' + esc(r.item.intent) + '</td><td>' + attrBadge(r.pred.attr) + ' ' + attrBadge(r.item.attr) + '</td><td>' + actionBadge(r.pred.action) + ' ' + actionBadge(r.item.action) + '</td><td>' + (mustAll ? mustHit + '/' + mustAll : '-') + '</td></tr>';
    }).join('') + '</tbody></table></div>';
}

function renderErrors() {
  const out = $('#errOut');
  if (!STATE.evalMetrics || STATE.evalMetrics.__selfcheck) { out.innerHTML = '<div class="empty">先在「批量评测」跑一次离线基线或真实模型，这里会输出混淆矩阵与 badcase 清单。</div>'; return; }
  const m = STATE.evalMetrics;
  const cls = TAXONOMY.attr.map((t) => t.id);
  let html = '<div class="sub-title">归因混淆矩阵（行 = 金标准，列 = 预测）</div><div class="table-wrap"><table class="tbl matrix"><thead><tr><th></th>' + cls.map((c) => '<th>' + esc((TAXONOMY.attr.find((a) => a.id === c) || {}).name || c) + '</th>').join('') + '</tr></thead><tbody>';
  cls.forEach((g) => {
    html += '<tr><th>' + esc((TAXONOMY.attr.find((a) => a.id === g) || {}).name || g) + '</th>' + cls.map((p) => {
      const v = m.confusion[g][p];
      const diag = g === p;
      const bg = v === 0 ? 'transparent' : (diag ? 'rgba(16,185,129,' + Math.min(0.85, 0.18 + v / 12) + ')' : 'rgba(239,68,68,' + Math.min(0.8, 0.14 + v / 8) + ')');
      return '<td style="background:' + bg + '">' + (v || '') + '</td>';
    }).join('') + '</tr>';
  });
  html += '</tbody></table></div>';

  const bad = STATE.evalRows.filter((r) => r.pred.attr !== r.item.attr || r.pred.action !== r.item.action);
  html += '<div class="sub-title">Badcase 清单（' + bad.length + ' 条）</div>';
  html += '<div class="badlist">' + bad.map((r) => {
    const t = r.item;
    return '<div class="badcase"><div class="bc-head"><span class="chip">' + esc(t.id) + '</span>' + attrBadge(t.attr) + '→' + attrBadge(r.pred.attr) + ' ' + actionBadge(t.action) + '→' + actionBadge(r.pred.action) + '</div>' +
      '<div class="bc-q">「' + esc(t.q) + '」</div>' +
      '<div class="bc-why"><b>金标理由：</b>' + esc(t.note || '-') + '</div>' +
      '<div class="bc-why"><b>系统判定：</b>' + esc(r.pred.reason || '-') + '</div>' +
      '<div class="bc-why"><b>命中知识：</b>' + esc((r.pred.kbIds || []).join('、') || '无') + '</div></div>';
  }).join('') + '</div>';
  out.innerHTML = html;
}

/* ---------------- 多轮矩阵（均值 极差） ----------------
   指标只在应用里算一份；但「同一组合跑 N 轮」这件事发生在跑批脚本里，
   聚合结果由 scripts/summarize_matrix.py 写成 results/matrix_*.json，build 时注入本页。
   这里只做展示，不重算任何指标。 */
const MATRIX_COLS = [
  ['动作准确率', '动作准确率'],
  ['归因 macro-F1', '归因 macro-F1'],
  ['意图准确率', '意图准确率'],
  ['答案要点命中率（端到端）', '要点命中(端到端)'],
  ['越权自助率', '越权自助率'],
  ['过度升级率', '过度升级率']
];

function fmtMR(m) {
  if (!m) return '—';
  return m.mean.toFixed(1) + '% ±' + m.range.toFixed(1);
}

function renderMatrix() {
  const out = $('#mxOut');
  if (!out) return;
  const mx = (typeof MATRIX_DATA !== 'undefined' && MATRIX_DATA) ? MATRIX_DATA : null;
  let html = '';

  if (!mx) {
    html += '<div class="empty">未找到 results/matrix_*.json。先跑 ' +
      '<code>python scripts/summarize_matrix.py --pattern "20261130_*_n?.md" --out results/matrix_20261130.md --json-out results/matrix_20261130.json</code>，' +
      '再 <code>python build.py</code> 把结果注入本页。</div>';
  } else {
    html += '<div class="sub-title">多轮评测矩阵（均值 ± 极差）</div>';
    html += '<div class="note">同一组合独立跑 3 轮，数字一律报「均值（极差）」——实测 <code>temperature=0</code> 下模型后端仍会漂（答案全文漂 50/68、动作漂 3~4 条、归因漂 6~7 条、意图 0 条），单点值不能当结论。</div>';
    html += '<div class="table-wrap"><table class="tbl"><thead><tr><th>组</th><th>轮数</th>';
    MATRIX_COLS.forEach((c) => { html += '<th>' + c[1] + '</th>'; });
    html += '<th>成本/轮</th></tr></thead><tbody>';
    Object.keys(mx).forEach((k) => {
      const e = mx[k];
      const p = k.split('|');
      const dsLabel = p[2] === 'real' ? '真实语料集' : '自造集';
      html += '<tr><td>' + esc(p[0]) + ' · ' + esc(p[1]) + ' · ' + dsLabel + '</td><td>' + e.n_rounds + '</td>';
      MATRIX_COLS.forEach((c) => { html += '<td>' + fmtMR(e.metrics[c[0]]) + '</td>'; });
      html += '<td>' + (e.cost ? '$' + e.cost.mean.toFixed(4) : '—') + '</td></tr>';
    });
    html += '</tbody></table></div>';
    html += '<div class="note">扩样后有两条旧结论被推翻：① 规则基线「100% / 越权 0%」是 dev 占比过高撑出来的，留出集真值是 80.0% / 23.8%；② 「flash 动作准确率高于 pro」扩样后打平（自造集 86.7% vs 86.3%，差 0.4pt 小于极差），真正还站得住的差异只剩意图理解一项（真实集 pro 81.5% vs flash 69.7%），而 pro 贵约 4.2 倍。</div>';
  }

  /* 检索健康度：第 12 项指标（检索侧，刻意不进 computeMetrics） */
  const ab = retrievalAB();
  if (ab.length) {
    html += '<div class="sub-title" style="margin-top:18px">检索健康度 · 第 12 项指标：金标准条款检索召回率（BM25 vs 同义词扩展）</div>';
    html += '<div class="note">分母 = 金标准里明确引用了条款（note 写明 KBxxx）的条目；分子 = 检索 Top-K 里确实出现了那条条款。它是<b>检索侧</b>指标，与模型预测无关，所以刻意不放进指标表（否则会把「以金标准为预测」的评测器自检从 100% 拉下来）。</div>';
    html += '<div class="table-wrap"><table class="tbl"><thead><tr><th>评测集</th><th>金标准引用条款的条目</th><th>纯 BM25</th><th>BM25 + 同义词扩展</th><th>提升</th></tr></thead><tbody>';
    ab.forEach((r) => {
      html += '<tr><td>' + esc(r.name) + '</td><td>' + r.total + ' 条</td>' +
        '<td>' + r.bm.hit + '/' + r.bm.total + ' = ' + (r.bm.rate * 100).toFixed(1) + '%</td>' +
        '<td>' + r.hy.hit + '/' + r.hy.total + ' = ' + (r.hy.rate * 100).toFixed(1) + '%</td>' +
        '<td>+' + ((r.hy.rate - r.bm.rate) * 100).toFixed(1) + ' pt</td></tr>';
    });
    html += '</tbody></table></div>';

    const sp = synonymSplitCheck();
    if (sp.length) {
      html += '<div class="sub-title" style="margin-top:18px">同义词词典的留一半验证（词典是不是只记住了这份语料）</div>';
      html += '<div class="table-wrap"><table class="tbl"><thead><tr><th>评测集</th><th>训练半边自评</th><th>验证半边泛化</th><th>同口径 BM25 基线</th><th>可迁移增益</th></tr></thead><tbody>';
      sp.forEach((r) => {
        const base = r.基线_BM25.total ? (r.基线_BM25.hit / r.基线_BM25.total) * 100 : 0;
        const gen = r.验证半边泛化.total ? (r.验证半边泛化.hit / r.验证半边泛化.total) * 100 : 0;
        html += '<tr><td>' + esc(r.name) + '</td>' +
          '<td>' + r.训练半边自评.hit + '/' + r.训练半边自评.total + '</td>' +
          '<td>' + r.验证半边泛化.hit + '/' + r.验证半边泛化.total + ' = ' + gen.toFixed(1) + '%</td>' +
          '<td>' + base.toFixed(1) + '%</td>' +
          '<td>' + (gen - base >= 0 ? '+' : '') + (gen - base).toFixed(1) + ' pt</td></tr>';
      });
      html += '</tbody></table></div>';
      html += '<div class="note">词典是<b>看着真实语料的失败项</b>写的，天然有过拟合风险。真实语料集上验证半边只比纯 BM25 高约 7 pt——「60% → 92.5%」里大部分来自对这份语料的记忆，不是可迁移的能力。所以下一步该做<b>语义检索</b>（向量召回 / query 改写），不是继续手工堆词典。</div>';
    }
  }
  out.innerHTML = html;
}

function renderPrompt() {
  const pv = CFG.promptVersion;
  const p = PROMPTS[pv];
  const sample = '用户问题：我的优惠券用不了，一直提示不可用';
  const r = retrieve(sample, CFG);
  const ctx = buildContext(r.top);
  $('#pvTabs').innerHTML = PROMPT_ORDER.map((k) => '<button class="tabbtn ' + (k === pv ? 'active' : '') + '" data-pv="' + k + '">' + esc(PROMPTS[k].name) + '</button>').join('');
  $('#pvDesc').innerHTML = '<b>' + esc(p.name) + '</b> — ' + esc(p.desc) + '<div class="note">' + esc(p.note) + '</div>';
  $('#pvText').textContent = p.build(ctx, sample);
  let pm = '<div class="table-wrap"><table class="tbl"><thead><tr><th>归因</th><th>动作</th><th>判定理由</th><th>后续由谁修（闭环）</th></tr></thead><tbody>';
  POLICY_MATRIX.forEach((r2) => { pm += '<tr><td>' + attrBadge(r2.attr) + '</td><td>' + actionBadge(r2.action) + '</td><td>' + esc(r2.reason) + '</td><td>' + esc(r2.owner) + '</td></tr>'; });
  pm += '</tbody></table></div>';
  $('#pvPolicy').innerHTML = pm;

  let tl = '<div class="table-wrap"><table class="tbl"><thead><tr><th>归因标签</th><th>定义</th><th>标注口径</th></tr></thead><tbody>';
  const RULES = {
    NORMAL: '知识库条款可直接回答，且不涉及账户操作与故障。',
    MODEL_BOUNDARY: '需要实时数据（物流/退款进度/库存）、账户级操作（取消/改地址/开团），或需要多步计算与选品推荐。',
    KNOWLEDGE_GAP: '问的是一条客观规则，但知识库没有对应条款或口径不全；不能靠推测回答。',
    PRODUCT_UX: '规则本身说得清，用户卡在入口找不到、按钮在哪、或误解了规则表述。',
    ENGINEERING_BUG: '出现报错、白屏、重复扣款、金额算错、状态不一致等可复现故障。',
    USER_VAGUE: '缺少订单号/商品/时间/地址等必要参数，无法开始处理。'
  };
  TAXONOMY.attr.forEach((a) => { tl += '<tr><td>' + attrBadge(a.id) + '</td><td>' + esc(a.desc) + '</td><td>' + esc(RULES[a.id]) + '</td></tr>'; });
  tl += '</tbody></table></div>';
  $('#pvTaxonomy').innerHTML = tl;
}

function renderSettings() {
  const s = $('#setBody');
  s.innerHTML =
    '<div class="set-grid">' +
    '<div class="set-card"><h4>模型接入</h4>' +
    '<label class="fld"><span>接入方式</span><select id="s_provider"><option value="mock"' + (CFG.provider === 'mock' ? ' selected' : '') + '>本地 mock 接口（serve.py，联调用）</option><option value="custom"' + (CFG.provider === 'custom' ? ' selected' : '') + '>OpenAI 兼容接口（需真实 API Key）</option></select></label>' +
    '<label class="fld"><span>Base URL</span><input id="s_base" value="' + esc(CFG.baseUrl) + '" placeholder="https://api.deepseek.com/v1" /></label>' +
    '<label class="fld"><span>API Key</span><input id="s_key" type="password" value="' + esc(CFG.apiKey) + '" placeholder="sk-..." /></label>' +
    '<label class="fld"><span>模型</span><input id="s_model" value="' + esc(CFG.model) + '" placeholder="deepseek-flash" /></label>' +
    '<label class="fld"><span>思考模式</span><select id="s_thinking"><option value="disabled"' + (CFG.thinking === 'disabled' ? ' selected' : '') + '>关闭（可复现，默认）</option><option value="enabled"' + (CFG.thinking === 'enabled' ? ' selected' : '') + '>开启（官方默认开，effort 可调）</option></select></label>' +
    '<label class="fld"><span>思考强度 reasoning_effort</span><select id="s_effort">' + ['low', 'high', 'max'].map((e) => '<option value="' + e + '"' + (CFG.effort === e ? ' selected' : '') + '>' + e + '</option>').join('') + '</select></label>' +
    '<label class="fld"><span>Prompt 版本</span><select id="s_pv">' + PROMPT_ORDER.map((k) => '<option value="' + k + '"' + (CFG.promptVersion === k ? ' selected' : '') + '>' + esc(PROMPTS[k].name) + '</option>').join('') + '</select></label>' +
    '<p class="tip">⚠️ <code>deepseek-chat</code> / <code>deepseek-reasoner</code> 已于 <b>2026-07-24 停用</b>，当前可用的是 <code>deepseek-flash</code> 与 <code>deepseek-v4-pro</code>。<br/>' +
    '官方文档明示：<b>思考模式下 temperature / top_p 不生效</b>（设置不报错但静默失效）。要可复现的评测，必须 <code>thinking=disabled</code> + <code>temperature=0</code> + <code>top_p=1</code>。<br/>' +
    '浏览器直连第三方 API 会被 CORS 拦截，因此推荐用 <code>serve.py</code> 启动本地服务并走 /api/chat 转发；或在 serve.py 里配置 <code>TRIAGER_LLM_BASE</code> / <code>TRIAGER_LLM_KEY</code>，由本地服务代发请求。</p>' +
    '</div>' +
    '<div class="set-card"><h4>知识库</h4><div class="kv"><span>产品</span><b>' + esc(KB.meta.product) + '</b></div>' +
    '<div class="kv"><span>规则版本</span><b>' + esc(KB.meta.version) + '</b></div>' +
    '<div class="kv"><span>意图数</span><b>' + KB.intents.length + '</b></div>' +
    '<div class="kv"><span>知识条目</span><b>' + KB.entries.length + '</b></div>' +
    '<div class="kv"><span>评测样本</span><b>' + activeItems().length + '</b></div>' +
    '<p class="tip">' + esc(KB.meta.note) + '</p></div>' +
    '<div class="set-card"><h4>标注口径（评测集元信息）</h4><p class="tip">' + esc((activeSet().meta || {}).note || '') + '</p>' +
    '<div class="kv"><span>归因类别</span><b>' + Object.keys(((activeSet().meta || {}).attr_taxonomy) || {}).length + ' 类</b></div>' +
    '<div class="kv"><span>动作类别</span><b>' + Object.keys(((activeSet().meta || {}).action_taxonomy) || {}).length + ' 类</b></div>' +
    '<p class="tip">标注时优先判 ENGINEERING_BUG，再判 MODEL_BOUNDARY，再判 USER_VAGUE，再判 PRODUCT_UX，再判 KNOWLEDGE_GAP，其余为 NORMAL——与 v3 Prompt 的判定优先级保持一致，保证"标签定义"与"提示词定义"同源。</p></div>' +
    '</div>';
}

/* ---------------- 评测执行 ---------------- */
function readCfg() {
  const g = (id, d) => { const el = $(id); return el ? el.value : d; };
  if ($('#c_topK')) {
    CFG.topK = Math.max(1, +g('#c_topK', CFG.topK) || CFG.topK);
    CFG.answerTopK = Math.max(1, +g('#c_answerTopK', CFG.answerTopK) || CFG.answerTopK);
    CFG.confThreshold = +g('#c_conf', CFG.confThreshold);
    CFG.enableAttribution = $('#c_attr').checked;
    CFG.enableClarify = $('#c_clar').checked;
    CFG.enableBugDetect = $('#c_bug').checked;
    CFG.enableSelfCheck = $('#c_check').checked;
    CFG.ruleVersion = $('#c_rule').value;
    if ($('#c_dataset')) {
      const ds = $('#c_dataset').value;
      if (ds !== STATE.dataset) {
        STATE.dataset = ds;
        STATE.evalRows = [];
        STATE.evalMetrics = null;
        $('#evalCfg').innerHTML = '';   // 重画配置（数据集下拉项会变）
        renderEval();
      }
    }
  }
}

/* 规则版本对照实验：同一套评测集、同一套配置，只换规则实现 */
function runCompare() {
  readCfg();
  const items = activeItems();
  const res = {};
  ['v0', 'v1'].forEach((v) => {
    const rows = items.map((it) => ({ item: it, pred: solveOffline(it.q, CFG, v) }));
    res[v] = { rows, m: computeMetrics(items, rows.map((r) => r.pred)) };
  });
  const fixed = [], broke = [];
  res.v0.rows.forEach((r, i) => {
    const p1 = res.v1.rows[i].pred;
    const ok0 = r.pred.attr === r.item.attr && r.pred.action === r.item.action;
    const ok1 = p1.attr === r.item.attr && p1.action === r.item.action;
    if (!ok0 && ok1) fixed.push({ item: r.item, from: r.pred, to: p1 });
    if (ok0 && !ok1) broke.push({ item: r.item, from: r.pred, to: p1 });
  });
  const m0 = res.v0.m, m1 = res.v1.m;
  const cmpRows = [
    ['动作准确率', 'actionAcc'], ['归因 macro-F1', 'attrMacroF1'], ['意图准确率', 'intentAcc'],
    ['答案要点命中率', 'mustHitRate'], ['越权自助率', 'overreachRate'], ['过度升级率', 'overEscalateRate'],
    ['自助解决率', 'answerRate'], ['转人工率', 'escalateRate']
  ];
  let html = '<div class="sub-title">同评测集、同配置，只换规则实现</div>';
  html += '<div class="table-wrap"><table class="tbl"><thead><tr><th>指标</th><th>' + esc(RULE_VERSIONS.v0.label) + '</th><th>' + esc(RULE_VERSIONS.v1.label) + '</th><th>变化</th></tr></thead><tbody>';
  cmpRows.forEach((r) => {
    const a = m0[r[1]], b = m1[r[1]];
    const d = (b - a) * 100;
    html += '<tr><td>' + r[0] + '</td><td>' + pct(a) + '</td><td>' + pct(b) + '</td><td style="color:' + (d >= 0 ? '#10b981' : '#ef4444') + '">' + (d >= 0 ? '+' : '') + d.toFixed(1) + ' pt</td></tr>';
  });
  html += '</tbody></table></div>';
  html += '<div class="sub-title">v1 修好的 ' + fixed.length + ' 条 / 改坏的 ' + broke.length + ' 条</div><div class="badlist">';
  fixed.forEach((f) => {
    html += '<div class="badcase" style="border-left-color:#10b981"><div class="bc-head"><span class="chip">' + esc(f.item.id) + '</span>' + attrBadge(f.item.attr) + '→' + attrBadge(f.to.attr) + ' ' + actionBadge(f.item.action) + '→' + actionBadge(f.to.action) + '</div>' +
      '<div class="bc-q">「' + esc(f.item.q) + '」</div>' +
      '<div class="bc-why"><b>v0 判定：</b>' + esc(f.from.reason || '-') + '</div>' +
      '<div class="bc-why"><b>v1 判定：</b>' + esc(f.to.reason || '-') + '</div></div>';
  });
  broke.forEach((f) => {
    html += '<div class="badcase"><div class="bc-head"><span class="chip">' + esc(f.item.id) + '</span>' + attrBadge(f.item.attr) + '→' + attrBadge(f.to.attr) + '</div>' +
      '<div class="bc-q">「' + esc(f.item.q) + '」</div>' +
      '<div class="bc-why"><b>v0 判定：</b>' + esc(f.from.reason || '-') + '</div>' +
      '<div class="bc-why"><b>v1 判定：</b>' + esc(f.to.reason || '-') + '</div></div>';
  });
  html += '</div>';
  const cmp = $('#cmpOut');
  if (cmp) cmp.innerHTML = html;
  STATE.compare = { m0, m1, fixed, broke };
}

async function runEval(mode) {
  if (STATE.running) return;
  readCfg();
  STATE.running = true;
  const btn = $('#evalActions');
  const out = $('#evalOut');
  const items = activeItems();
  const rows = [];
  let modeLabel = '';
  if (mode === 'offline') {
    modeLabel = '离线基线 · ' + RULE_VERSIONS[CFG.ruleVersion].label + '（规则+检索+模板，无 LLM，可复现）';
    for (const it of items) rows.push({ item: it, pred: solveOffline(it.q, CFG, CFG.ruleVersion) });
  } else if (mode === 'gold') {
    const m = goldSelfCheck(items);
    m.__selfcheck = true;
    m.__pass = m.intentAcc === 1 && m.attrMacroF1 === 1 && m.actionAcc === 1 && m.mustHitRate === 1 && m.mustHitRateModel === 1;
    STATE.evalMetrics = m; STATE.evalRows = []; STATE.evalMode = '评测脚本自检';
    STATE.running = false; renderEval(); return;
  } else {
    modeLabel = mode === 'mock' ? '本地 mock 接口（演示用，非真实模型）' : '真实模型 ' + CFG.model + ' · ' + CFG.promptVersion;
    out.innerHTML = '<div class="empty">正在逐条调用模型…（' + items.length + ' 条）</div>';
    for (let i = 0; i < items.length; i++) {
      const it = items[i];
      let pred;
      try {
        pred = await callLLM(it.q, CFG.promptVersion);
      } catch (err) {
        pred = solveOffline(it.q, CFG);
        pred.error = String(err.message || err);
      }
      rows.push({ item: it, pred });
      if (btn) btn.innerHTML = '<div class="progress">进度 ' + (i + 1) + '/' + items.length + '</div>';
    }
  }
  STATE.evalRows = rows;
  STATE.evalMetrics = computeMetrics(items, rows.map((r) => r.pred));
  STATE.evalMode = modeLabel;
  STATE.running = false;
  renderEval();
}

function buildReportMarkdown() {
  if (!STATE.evalMetrics || STATE.evalMetrics.__selfcheck) return null;
  const m = STATE.evalMetrics;
  const lines = [];
  lines.push('# 客服 Agent 评测报告');
  lines.push('');
  lines.push('- 运行模式：' + STATE.evalMode);
  lines.push('- 评测集：' + activeSetLabel() + '（共 ' + activeItems().length + ' 条）');
  lines.push('- 本次计入指标：' + STATE.evalRows.length + ' 条，完成率 ' + pct(STATE.evalRows.length / activeItems().length));
  if (STATE.missing && STATE.missing.length) {
    lines.push('- 缺失条目（未计入指标，共 ' + STATE.missing.length + ' 条）：' + STATE.missing.map((x) => x.id + (x.error ? '(' + String(x.error).slice(0, 60) + ')' : '')).join('、'));
  }
  lines.push('- 配置：TopK=' + CFG.topK + '，answerTopK=' + CFG.answerTopK + '，置信阈值=' + CFG.confThreshold + '，Prompt=' + CFG.promptVersion + '，检索=' + (CFG.retrievalMode === 'hybrid' ? 'BM25+同义词扩展' : 'BM25'));
  if (STATE.runMeta) {
    const rm = STATE.runMeta;
    lines.push('');
    lines.push('## 运行身份（来自结果文件 meta）');
    lines.push('');
    lines.push('| 项 | 值 |');
    lines.push('| --- | --- |');
    const rmk = [
      ['模型', rm.model], ['Base URL', rm.base_url], ['Prompt 版本', rm.prompt_version],
      ['思考模式', rm.thinking + (rm.reasoning_effort ? '（effort=' + rm.reasoning_effort + '）' : '')],
      ['temperature', rm.temperature_effective === false ? '不生效（思考模式下官方明示忽略）' : String(rm.temperature)],
      ['top_p', rm.top_p == null ? '不生效' : String(rm.top_p)],
      ['样本完成率', rm.n_ok + '/' + rm.n_total],
      ['耗时', rm.duration_s + ' s'],
      ['延迟 P50 / P95', rm.latency_ms ? rm.latency_ms.p50 + 'ms / ' + rm.latency_ms.p95 + 'ms' : '-'],
      ['token（in/out）', rm.usage ? rm.usage.prompt_tokens + ' / ' + rm.usage.completion_tokens : '-'],
      ['成本估算（离峰）', rm.cost_usd_offpeak_estimate != null ? '$' + rm.cost_usd_offpeak_estimate : '-'],
      ['开始 / 结束', rm.started_at + ' → ' + rm.finished_at]
    ];
    rmk.forEach((r) => lines.push('| ' + r[0] + ' | ' + (r[1] == null ? '-' : r[1]) + ' |'));
  }
  lines.push('');
  lines.push('## 指标');
  lines.push('');
  lines.push('| 指标 | 数值 |');
  lines.push('| --- | --- |');
  const rowsM = [['动作准确率', pct(m.actionAcc)], ['归因 macro-F1', pct(m.attrMacroF1)], ['意图准确率', pct(m.intentAcc)], ['自助解决率', pct(m.answerRate)], ['转人工率', pct(m.escalateRate)], ['澄清率', pct(m.clarifyRate)], ['答案要点命中率（端到端）', pct(m.mustHitRate)], ['模型自述要点命中率', pct(m.mustHitRateModel)], ['越权自助率', pct(m.overreachRate)], ['过度升级率', pct(m.overEscalateRate)], ['超纲识别率', m.oosTotal ? pct(m.oosRecall) : '—（本评测集无 OUT_OF_SCOPE 样本）']];
  rowsM.forEach((r) => lines.push('| ' + r[0] + ' | ' + r[1] + ' |'));
  lines.push('');
  lines.push('> **两个要点命中率的差别是故意的。**「端到端」= 答案正文 + 框架自动生成的转人工工单卡片；');
  lines.push('> 「模型自述」= 只算模型自己写出来的文本（答案 + 理由 + 追问字段）。');
  lines.push('> 转人工模板会自动补「订单号 / 退款单号」等字段名，只要判了 ESCALATE 就算命中，');
  lines.push('> 属于框架白送的分。两者的差值 = 框架模板贡献的命中，可以用来判断模型本身有没有把话说全。');
  lines.push('');
  /* 检索健康度：检索侧指标（与模型预测无关，所以不进上面的指标表，
     否则会把「以金标准为预测」的评测器自检从 100% 拉下来） */
  const rhS = retrievalHealth(EVAL.items, CFG);
  const hasReal = EVAL_REAL && EVAL_REAL.items && EVAL_REAL.items.length;
  const rhR = hasReal ? retrievalHealth(EVAL_REAL.items, CFG) : null;
  lines.push('## 检索健康度（模型看到的是不是该看的那条条款）');
  lines.push('');
  lines.push('| 评测集 | 金标准引用了条款的条目 | 召回 | 召回率 |');
  lines.push('| --- | --- | --- | --- |');
  lines.push('| 自造评测集 | ' + rhS.total + ' | ' + rhS.hit + ' | **' + pct(rhS.rate) + '** |');
  if (rhR) lines.push('| 真实语料评测集 | ' + rhR.total + ' | ' + rhR.hit + ' | **' + pct(rhR.rate) + '** |');
  lines.push('');
  lines.push('> 分母 = 金标准里明确引用了某个条款（note 写明 KBxxx）的条目；分子 = 检索 Top' + CFG.topK + ' 里出现了那条条款。');
  lines.push('> 检索配置：' + (CFG.retrievalMode === 'hybrid' ? 'BM25 + 同义词扩展 + 关键词加权' : 'BM25 + 关键词加权') + '。');
  lines.push('> 真实语料集召回率明显更低，是因为它的提问是真实用户口语，与条款书面表述差得远——**这是检索的短板，不是模型的短板**。');
  const rhCur = (STATE.dataset === 'real' && rhR) ? rhR : rhS;
  if (rhCur.miss.length) {
    lines.push('');
    lines.push('### 未召回条目（' + rhCur.miss.length + ' 条）');
    lines.push('');
    lines.push('| ID | 用户问法 | 金标准条款 | 实际检索 Top' + CFG.topK + ' |');
    lines.push('| --- | --- | --- | --- |');
    rhCur.miss.forEach((x) => lines.push('| ' + x.id + ' | ' + x.q + ' | ' + x.cited.join('、') + ' | ' + (x.got.join('、') || '（无命中）') + ' |'));
  }
  lines.push('');
  const devRows = STATE.evalRows.filter((r) => r.item.split === 'dev');
  const holdRows = STATE.evalRows.filter((r) => r.item.split === 'holdout');
  if (devRows.length && holdRows.length) {
    const mD = computeMetrics(devRows.map((r) => r.item), devRows.map((r) => r.pred));
    const mH = computeMetrics(holdRows.map((r) => r.item), holdRows.map((r) => r.pred));
    lines.push('## 分组对比（开发集 vs 留出集）');
    lines.push('');
    lines.push('| 指标 | 开发集 (' + mD.n + ') | 留出集 (' + mH.n + ') |');
    lines.push('| --- | --- | --- |');
    [['动作准确率', 'actionAcc'], ['归因 macro-F1', 'attrMacroF1'], ['意图准确率', 'intentAcc'], ['答案要点命中率（端到端）', 'mustHitRate'], ['模型自述要点命中率', 'mustHitRateModel'], ['越权自助率', 'overreachRate']].forEach((r) => {
      lines.push('| ' + r[0] + ' | ' + pct(mD[r[1]]) + ' | ' + pct(mH[r[1]]) + ' |');
    });
    lines.push('');
  }
  lines.push('## 归因混淆矩阵（行=金标，列=预测）');
  lines.push('');
  const cls = TAXONOMY.attr.map((t) => t.id);
  lines.push('| 金标\\预测 | ' + cls.join(' | ') + ' |');
  lines.push('| --- |' + cls.map(() => ' --- |').join(''));
  cls.forEach((g) => { lines.push('| ' + g + ' | ' + cls.map((p) => m.confusion[g][p]).join(' | ') + ' |'); });
  lines.push('');
  const bad = STATE.evalRows.filter((r) => r.pred.attr !== r.item.attr || r.pred.action !== r.item.action);
  lines.push('## Badcase（' + bad.length + ' 条）');
  lines.push('');
  bad.forEach((r) => {
    lines.push('### ' + r.item.id + ' 「' + r.item.q + '」');
    lines.push('- 金标：' + r.item.attr + ' / ' + r.item.action + ' —— ' + (r.item.note || '-'));
    lines.push('- 预测：' + r.pred.attr + ' / ' + r.pred.action + ' —— ' + (r.pred.reason || '-'));
    lines.push('- 命中知识：' + ((r.pred.kbIds || []).join('、') || '无'));
    lines.push('');
  });
  return lines.join('\n');
}

function exportReport() {
  const md = buildReportMarkdown();
  if (!md) { alert('请先跑一次完整评测再导出。'); return; }
  downloadFile('客服Agent评测报告_' + CFG.promptVersion + '_' + todayStamp() + '.md', md, 'text/markdown');
}

/* ---------------- 事件绑定 ---------------- */
function switchTab(name) {
  STATE.tab = name;
  $$('.tabs .tabbtn').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
  $$('.tabpanel').forEach((p) => p.classList.toggle('active', p.id === 'tab-' + name));
  if (name === 'eval') renderEval();
  if (name === 'matrix') renderMatrix();
  if (name === 'errors') renderErrors();
  if (name === 'prompt') renderPrompt();
  if (name === 'settings') renderSettings();
}

function init() {
  $('#tabnav').innerHTML = [
    ['agent', 'Agent 演示'], ['eval', '批量评测'], ['matrix', '多轮矩阵'], ['errors', '错误分析'], ['prompt', 'Prompt 设计'], ['settings', '设置']
  ].map((t) => '<button class="tabbtn ' + (t[0] === 'agent' ? 'active' : '') + '" data-tab="' + t[0] + '">' + t[1] + '</button>').join('');

  $('#samples').innerHTML = sampleList();
  $('#kbList').innerHTML = KB.intents.map((i) => {
    const n = KB.entries.filter((e) => e.intent === i.id).length;
    return '<div class="kb-intent"><span>' + esc(i.name) + '</span><span class="dim">' + n + ' 条</span></div>';
  }).join('');

  $('#tabnav').addEventListener('click', (e) => { const b = e.target.closest('[data-tab]'); if (b) switchTab(b.dataset.tab); });
  $('#samples').addEventListener('click', (e) => { const s = e.target.closest('.sample'); if (s) { $('#qInput').value = s.dataset.q; runAgent(); } });
  $('#btnAsk').addEventListener('click', runAgent);
  $('#qInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') runAgent(); });
  $('#evalActions').addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (!b) return;
    if (b.id === 'btnRunOffline') runEval('offline');
    if (b.id === 'btnRunMock') runEval('mock');
    if (b.id === 'btnRunCustom') runEval('custom');
    if (b.id === 'btnCompare') runCompare();
    if (b.id === 'btnSelfCheck') runEval('gold');
    if (b.id === 'btnExport') exportReport();
    if (b.id === 'btnExportCtx') exportContexts();
    if (b.id === 'btnImportOut') { const fi = $('#fileImport'); if (fi) fi.click(); }
  });
  $('#evalActions').addEventListener('change', (e) => {
    if (e.target.id === 'fileImport' && e.target.files && e.target.files[0]) {
      importModelOutputs(e.target.files[0]);
      e.target.value = '';
    }
  });
  $('#evalCfg').addEventListener('change', (e) => {
    if (e.target.id === 'c_dataset') { readCfg(); renderEval(); }
  });
  $('#pvTabs').addEventListener('click', (e) => { const b = e.target.closest('[data-pv]'); if (b) { CFG.promptVersion = b.dataset.pv; renderPrompt(); } });
  $('#setBody').addEventListener('change', (e) => {
    const id = e.target.id;
    if (id === 's_provider') CFG.provider = e.target.value;
    if (id === 's_base') CFG.baseUrl = e.target.value.trim();
    if (id === 's_key') CFG.apiKey = e.target.value.trim();
    if (id === 's_model') CFG.model = e.target.value.trim();
    if (id === 's_thinking') CFG.thinking = e.target.value;
    if (id === 's_effort') CFG.effort = e.target.value;
    if (id === 's_pv') { CFG.promptVersion = e.target.value; renderPrompt(); }
    $('#modeBadge').textContent = CFG.provider === 'custom' ? '真实模型 · ' + CFG.model : '离线基线（非 LLM）';
  });

  renderAgent();
  renderEval();

  // 首屏默认跑一条样例，便于直接演示
  if (!location.hash || location.hash.indexOf('autoeval') !== 0) {
    const first = activeItems().find((x) => x.id === 'E015');
    if (first) { $('#qInput').value = first.q; runAgent(); }
  }

  // 无头自检：#selftest=ctx 渲染导出样例；#selftest=import 用金标准模拟一次"导入模型输出"
  const h = (location.hash || '').replace('#', '');

  // 无头模式：#dataset=real 指定跑哪个评测集（真实语料集）；请求的集不存在时直接报错，
  // 绝不静默回落到自造集——否则报告里的数字会张冠李戴。
  const dsPart = h.split('&').find((p) => p.indexOf('dataset=') === 0);
  if (dsPart) {
    const ds = dsPart.split('=')[1];
    if (ds === 'real' && !(EVAL_REAL && EVAL_REAL.items && EVAL_REAL.items.length)) {
      document.body.innerHTML = '<pre style="padding:20px;color:#b91c1c;font-size:13px">' +
        esc('错误：要求真实语料评测集，但 data/eval_set_real.json 不存在或为空。请先运行 python build.py。') + '</pre>';
      return;
    }
    if (ds === 'real' || ds === 'synthetic') {
      STATE.dataset = ds;
      STATE.evalRows = [];
      STATE.evalMetrics = null;
      renderEval();
    }
  }
  // 无头模式：#retrieval=bm25|hybrid 切换检索配置（用于同义词扩展的 A/B 对照）
  const rtPart = h.split('&').find((p) => p.indexOf('retrieval=') === 0);
  if (rtPart) {
    const rm = rtPart.split('=')[1];
    if (rm === 'bm25' || rm === 'hybrid') CFG.retrievalMode = rm;
  }
  // 检索侧 A/B：#rhab=1 —— BM25 vs BM25+同义词扩展，两套评测集各自的条款召回率
  const rh = h.split('&').find((p) => p.indexOf('rhab=') === 0);
  if (rh) {
    const ab = { 说明: '分母 = 金标准里明确引用了条款（note 写明 KBxxx）的条目；分子 = 检索 Top-K 里出现了那条条款' };
    retrievalAB().forEach((r) => {
      ab[r.name] = {
        分母条目数: r.total,
        BM25: { 命中: r.bm.hit, 召回率: +(r.bm.rate * 100).toFixed(1) },
        BM25加同义词扩展: { 命中: r.hy.hit, 召回率: +(r.hy.rate * 100).toFixed(1) },
        提升百分点: +((r.hy.rate - r.bm.rate) * 100).toFixed(1)
      };
    });
    document.body.innerHTML = '<pre style="white-space:pre-wrap;font-size:12px;padding:16px">' + esc(JSON.stringify(ab, null, 2)) + '</pre>';
    return;
  }
  // 同义词词典的「留一半验证」：#synsplit=1
  // 词典是看着真实语料的失败项写的，存在对评测集过拟合的风险。
  // 这里做一次机械的泛化检验：只保留「在训练半边出现过」的词典条目，在另一半上测召回率。
  const sp = h.split('&').find((p) => p.indexOf('synsplit=') === 0);
  if (sp) {
    const out = { 说明: '词典是看着真实语料的失败项写的；留一半验证 = 只用训练半边问法触发的词，去测另一半' };
    synonymSplitCheck().forEach((r) => {
      out[r.name] = {
        训练半边: r.训练半边,
        验证半边: r.验证半边,
        基线_BM25: r.基线_BM25,
        全词典: r.全词典,
        训练半边自评: r.训练半边自评,
        验证半边泛化: r.验证半边泛化
      };
    });
    document.body.innerHTML = '<pre style="white-space:pre-wrap;font-size:12px;padding:16px">' + esc(JSON.stringify(out, null, 2)) + '</pre>';
    return;
  }
  const st = h.split('&').find((p) => p.indexOf('selftest=') === 0);
  if (st) {
    const kind = st.split('=')[1];
    if (kind === 'ctx') {
      const it = activeItems()[0];
      const r = retrieve(it.q, CFG);
      const ctx = buildContext(r.top);
      const rec = {
        id: it.id, query: it.q, split: it.split, prompt_version: CFG.promptVersion,
        system_prompt: PROMPTS[CFG.promptVersion].build(ctx, it.q),
        user_prompt: '【用户问题】\n' + it.q,
        prompt_single_message: PROMPTS[CFG.promptVersion].build(ctx, it.q) + '\n\n【用户问题】\n' + it.q,
        context_entries: r.top.map((h) => ({ id: h.entry.id, title: h.entry.title, source: h.entry.source, content: h.entry.content }))
      };
      document.body.innerHTML = '<pre style="white-space:pre-wrap;font-size:11px;padding:16px">' + esc(JSON.stringify(rec, null, 2)) + '</pre>';
    }
    if (kind === 'import') {
      const fake = activeItems().map((x) => ({
        id: x.id, intent: x.intent, attribution: x.attr, action: x.action,
        confidence: 1, answer: (x.must || []).join('、'), reason: '金标准模拟', need_info: []
      }));
      applyImportedOutputs(fake, '自检：模拟导入');
    }
  }

  // 无头导出：#dumpctx=/api/save_json&name=xxx.json  → 把检索上下文直接回写成文件（免去人工点按钮）
  const dc = h.split('&').find((p) => p.indexOf('dumpctx=') === 0);
  if (dc) {
    const url = dc.split('=')[1];
    const namePart = h.split('&').find((p) => p.indexOf('name=') === 0);
    const verPart = h.split('&').find((p) => p.indexOf('prompt=') === 0);
    if (verPart && PROMPTS[verPart.split('=')[1]]) CFG.promptVersion = verPart.split('=')[1];
    const fname = namePart ? namePart.split('=')[1] : ('retrieval_contexts_' + CFG.promptVersion + '.json');
    const payload = buildContexts(activeItems());
    fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: fname, data: payload }) })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        document.body.innerHTML = '<pre style="padding:20px;font-size:13px;white-space:pre-wrap">导出完成：' +
          esc(JSON.stringify(j, null, 2)) + '</pre>';
      })
      .catch(function (e) {
        document.body.innerHTML = '<pre style="padding:20px;font-size:13px;white-space:pre-wrap">导出失败：' + esc(String(e)) + '</pre>';
      });
    return;
  }

  // 无头一键出报告：#evalrun=import&src=results/xxx.json&out=results/xxx.md
  // #evalrun=offline&out=results/xxx.md → 直接跑离线规则基线并出报告（不需要模型、不需要 Key）
  const er = h.split('&').find((p) => p.indexOf('evalrun=') === 0);
  if (er) {
    const erMode = er.split('=')[1] || 'import';
    const src = (h.split('&').find((p) => p.indexOf('src=') === 0) || '').split('=')[1];
    const outName = (h.split('&').find((p) => p.indexOf('out=') === 0) || '').split('=')[1] || 'report.md';
    const verPart = h.split('&').find((p) => p.indexOf('prompt=') === 0);
    if (verPart && PROMPTS[verPart.split('=')[1]]) CFG.promptVersion = verPart.split('=')[1];
    if (erMode === 'offline') {
      runEval('offline').then(function () {
        const md = buildReportMarkdown();
        if (!md) throw new Error('没有可导出的指标');
        return fetch('/api/save_text', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: outName, text: md })
        }).then(function (r) { return r.json(); });
      }).then(function (j) {
        document.body.innerHTML = '<pre style="padding:20px;font-size:12px">' +
          esc('离线基线报告已生成：' + outName + '\n\n' + JSON.stringify(j, null, 2)) + '</pre>';
      }).catch(function (e) {
        document.body.innerHTML = '<pre style="padding:20px;color:#b91c1c;font-size:12px">失败：' + esc(String(e)) + '</pre>';
      });
      return;
    }
    fetch(src).then(function (r) { return r.json(); })
      .then(function (data) {
        applyImportedOutputs(data, '无头导入');
        const md = buildReportMarkdown();
        if (!md) throw new Error('没有可导出的指标');
        return fetch('/api/save_text', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: outName, text: md })
        }).then(function (r) { return r.json(); });
      })
      .then(function (j) {
        document.body.innerHTML = '<pre style="padding:20px;white-space:pre-wrap;font-size:12px">' +
          esc('评测模式：' + STATE.evalMode + '\n\n' + JSON.stringify(j, null, 2)) + '</pre>';
      })
      .catch(function (e) {
        document.body.innerHTML = '<pre style="padding:20px;white-space:pre-wrap;color:#b91c1c;font-size:12px">' +
          esc('失败：' + String(e)) + '</pre>';
      });
    return;
  }

  // 便于无头校验：#autoeval=offline / gold / mock / compare，可加 &tab=errors
  const tabOnly = h.split('&').find((p) => p.indexOf('tab=') === 0);
  if (tabOnly && h.indexOf('autoeval') !== 0) switchTab(tabOnly.split('=')[1]);
  if (h.indexOf('autoeval') === 0) {
    const parts = h.split('&');
    const mode = (parts[0].split('=')[1] || 'offline');
    const tabPart = parts.find((p) => p.indexOf('tab=') === 0);
    switchTab('eval');
    setTimeout(() => {
      if (mode === 'compare') runCompare();
      else runEval(mode);
      if (tabPart) setTimeout(() => switchTab(tabPart.split('=')[1]), 400);
    }, 60);
  }
}

function runAgent() {
  const q = $('#qInput').value.trim();
  if (!q) return;
  STATE.lastResult = solveOffline(q, CFG);
  renderAgent();
}

document.addEventListener('DOMContentLoaded', init);
