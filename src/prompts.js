/* ============================================================
   分诊台 Triager —— Prompt 与策略资产
   三个版本体现 System Prompt 的迭代逻辑：
   v1 只会答  →  v2 会分类并结构化  →  v3 收紧边界 + few-shot + 优先级
   ============================================================ */

const TAXONOMY = {
  attr: [
    { id: 'NORMAL',           name: '常规咨询',   desc: '知识库可直答，不涉及账户操作与故障', color: '#3b82f6' },
    { id: 'MODEL_BOUNDARY',   name: '模型能力边界', desc: '需实时/账户数据，或需多步推理与推荐能力', color: '#8b5cf6' },
    { id: 'KNOWLEDGE_GAP',    name: '知识缺失',   desc: '规则客观存在，但知识库未收录或口径不完整', color: '#f59e0b' },
    { id: 'PRODUCT_UX',       name: '产品体验歧义', desc: '规则说得清，是入口/文案/流程让人误解', color: '#ec4899' },
    { id: 'ENGINEERING_BUG',  name: '工程 Bug',   desc: '报错、白屏、金额或状态不一致', color: '#ef4444' },
    { id: 'USER_VAGUE',       name: '表达模糊',   desc: '缺订单号/商品/时间等必要参数', color: '#64748b' }
  ],
  action: [
    { id: 'ANSWER',   name: '自助解决', desc: '直接给答案', color: '#10b981' },
    { id: 'CLARIFY',  name: '澄清追问', desc: '先问一次缺失参数', color: '#0ea5e9' },
    { id: 'ESCALATE', name: '转人工',  desc: '生成带上下文的工单', color: '#ef4444' }
  ]
};

/* 决策策略矩阵：归因 → 动作 → 理由 → 后续由谁修（闭环） */
const POLICY_MATRIX = [
  { attr: 'NORMAL',          action: 'ANSWER',   reason: '知识库命中且口径明确，直接给结论', owner: '知识运营（维护口径）' },
  { attr: 'PRODUCT_UX',      action: 'ANSWER',   reason: '先解决用户当下问题，同时把体验问题记入待优化清单', owner: '产品（入口/文案优化）' },
  { attr: 'USER_VAGUE',      action: 'CLARIFY',  reason: '缺关键参数，先追问一次；追问后仍缺则转人工', owner: '客服（话术优化）' },
  { attr: 'KNOWLEDGE_GAP',   action: 'ESCALATE', reason: '答案不可编造，转人工并标记"知识库待补充"', owner: '知识运营（补条款）' },
  { attr: 'MODEL_BOUNDARY',  action: 'ESCALATE', reason: '涉及账户级操作或实时数据，Agent 无权限也不承诺', owner: '产品（考虑开放接口）' },
  { attr: 'ENGINEERING_BUG', action: 'ESCALATE', reason: '派发研发工单，附页面路径、时间点、报错码', owner: '研发（修复）' }
];

/* 转人工工单需补充的信息：按意图给出差异化字段 */
const ESCALATE_FIELDS = {
  refund_progress:  ['订单号', '退款单号', '发起时间'],
  refund_apply:     ['订单号', '订单状态', '退款原因'],
  shipping_delay:   ['订单号', '下单时间', '商品ID'],
  logistics_track:  ['订单号', '物流单号', '发生时间'],
  after_sale_repair:['订单号', '故障描述', '照片或视频'],
  return_policy:    ['订单号', '签收时间', '商品状态'],
  invoice:          ['订单号', '报错码', '截图'],
  coupon:           ['订单号', '券ID', '支付流水号'],
  price_protect:    ['订单号', '对比价格截图', '下单时间'],
  membership:       ['会员ID', '扣费时间', '扣费金额'],
  product_quality:  ['订单号', '商品照片', '是否就医及凭证'],
  wrong_item:       ['订单号', '开箱视频', '实际商品清单'],
  delivery_area:    ['收货地址', '下单时间', '截图'],
  account_auth:     ['微信/小程序版本', '手机型号', '截图'],
  privacy:          ['场景说明', '收到信息的号码或链接', '截图'],
  stock:            ['商品链接', '期望到货时间', '截图'],
  group_buy:        ['拼团订单号', '剩余人数', '截图'],
  complaint:        ['投诉事项', '相关订单号', '时间线'],
  activity:         ['活动名称', '订单号', '截图'],
  b2b:              ['企业名称', '税号', '订单号'],
  OUT_OF_SCOPE:     ['用户原始问题', '期望场景', '订单号或商品']
};

/* 澄清话术：按意图只问一个参数 */
const CLARIFY_TEMPLATES = {
  refund_apply:  '为了帮您准确查询，方便提供一下订单号吗？（在小程序「我的-我的订单」可以看到）',
  delivery_area: '麻烦提供一下收货地址（省市区即可），我帮您查一下是否在配送范围内？',
  complaint:     '为了帮您准确转达，麻烦说明一下具体投诉事项（如订单号、问题现象）？',
  default:       '麻烦补充一下订单号或商品名称，我才能准确查询～'
};

/* ---------------- System Prompt v1 / v2 / v3 ----------------
   模板正文放在 data/prompts.json（唯一事实来源）：
   src/prompts.js 只做占位符替换，构建脚本据此生成 docs/Prompt原文_v1v2v3.md，
   保证「线上判定 / 评测 / 文档」三处逐字一致。 */

const PROMPTS = {};
(function () {
  const data = (typeof PROMPTS_DATA !== 'undefined') ? PROMPTS_DATA : { v1: {}, v2: {}, v3: {} };
  Object.keys(data).forEach(function (k) {
    if (k === 'meta') return;
    const p = data[k] || {};
    PROMPTS[k] = {
      name: p.name || k,
      desc: p.desc || '',
      note: p.note || '',
      build: function (ctx, q) {
        // 意图清单从 KB.intents 现场渲染，避免在模板里手写一份会与知识库漂移的副本。
        // v2/v3 的模板里写了「从意图清单中选一个」却从没给过清单，是 v4 修掉的历史 bug。
        var intents = '';
        try {
          if (typeof KB !== 'undefined' && KB && KB.intents && KB.intents.length) {
            intents = KB.intents.map(function (i) { return i.id + '（' + i.name + '）'; }).join('、');
          }
        } catch (e) { intents = ''; }
        return String(p.template || '')
          .split('__CONTEXT__').join(ctx || '')
          .split('__INTENTS__').join(intents)
          .split('__QUERY__').join(q || '');
      }
    };
  });
})();

const PROMPT_ORDER = Object.keys(PROMPTS);
