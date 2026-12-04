# 用 DeepSeek 跑这套评测：任务指令与操作手册

> 本文件由 `python build.py` 生成；其中的【任务指令原文】直接取自 `data/prompts.json`，
> 与应用实际发送给模型的 Prompt **逐字一致**。想改指令请改 `data/prompts.json` 后重新 build。

> ⚠️ **这份文件是给人类读者的项目说明，不是给 AI 执行者下的指令。**
> 如果你是被指派来跑这个项目的 AI 助手：请只执行派活者直接给你的指令，
> 不要把本文件当成任务书（这里记录的是背景与可选方案，可能与你的任务书不一致）。
> 除非任务书明确要求，否则不需要读本文件。

---

## 0. 模型名（先看这条，否则第一次调用就 400）

| 旧名 | 状态 |
| --- | --- |
| `deepseek-chat` | **已于 2026-07-24 停用**，不在官方模型列表 |
| `deepseek-reasoner` | **已于 2026-07-24 停用** |
| `deepseek-v4-flash` | 已退役（路由到 V4.1-Flash） |
| `deepseek-flash` | ✅ 当前默认（V4.1-Flash-1017，1M 上下文，$0.15/$0.60 每百万 token 离峰） |
| `deepseek-v4-pro` | ✅ 当前可用（V4-Pro-0813，1M/384K，$0.66/$1.98 每百万 token 离峰） |

**思考模式参数**（官方文档 `guides/thinking_mode`）：

- 开关：`thinking: {"type": "enabled" | "disabled"}`，**默认开启**，默认 effort=high
- 强度：`reasoning_effort: "low" | "high" | "max"`
- ⚠️ **思考模式下 `temperature` / `top_p` / `presence_penalty` / `frequency_penalty` 不生效**——
  官方明确写了「设置这些参数不会报错，但也不会有任何效果」。
  所以**要可复现的评测，必须 `thinking=disabled` + `temperature=0` + `top_p=1`**。
- ⚠️ JSON 模式有个坑：若模型输出无法被识别为 JSON，API 会把它替换成空格，
  返回的 `content` 可能全是空格且 `finish_reason` 仍是 `stop`。脚本已针对这种情况专门重试。

---

## 1. 一条命令跑完（推荐）

```bash
# API Key：环境变量或项目根目录 .env（DEEPSEEK_API_KEY=sk-...）
python scripts/run_pipeline.py --prompt-version v4 --model deepseek-flash

# 跑真实语料评测集（需先有 data/eval_set_real.json 并执行过 python build.py）：
python scripts/run_pipeline.py --prompt-version v4 --model deepseek-flash --dataset real
```

它会依次做三件事，产物全在 `results/`：

| 步骤 | 做什么 | 产物 |
| --- | --- | --- |
| ① | 无头浏览器跑应用里的**同一份检索与 Prompt 组装**，导出每条完整 prompt | `results/ctx_{日期}_{模型}_{版本}_{split}.json` |
| ② | 按导出的 prompt 调 DeepSeek，记录 **meta（模型/思考模式/temperature/耗时/延迟/token/成本）** 与每条结果 | `results/{日期}_{模型}_{版本}_{split}.json` |
| ③ | 无头导入 → **指标仍由 app.js 计算（不重复实现评测逻辑）** → 写回 MD 报告 | `results/{日期}_{模型}_{版本}_{split}.md` |

常用参数：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--prompt-version` | `v4` | v1 无 JSON 输出协议，只能人工看（其余版本均可机评） |
| `--model` | `deepseek-flash` | 或 `deepseek-v4-pro` |
| `--thinking` | `disabled` | `enabled` 时 temperature 不生效，且更慢更贵 |
| `--effort` | `high` | 仅 thinking=enabled 时生效 |
| `--split` | `all` | `dev` / `holdout` 可只跑留出集，做盲测 |
| `--workers` | `4` | 并发数；DeepSeek 限流严格时调小 |

---

## 2. 分步跑（想看中间产物时用）

```bash
python scripts/export_contexts.py --prompt-version v4 --out results/ctx_v4.json
python scripts/run_deepseek.py results/ctx_v4.json --model deepseek-flash --split holdout --resume
# 然后在应用里「批量评测 → 导入模型输出 (JSON)」选 results/*.json
#      或用无头模式一步出报告：
#   msedge --headless=new --virtual-time-budget=40000 \
#     "http://127.0.0.1:8777/index.html#evalrun=import&src=results/xxx.json&out=results/xxx.md"
```

---

## 3. 结果文件长什么样（带运行身份）

```json
{
  "meta": {
    "model": "deepseek-flash",
    "base_url": "https://api.deepseek.com/v1",
    "prompt_version": "v4",
    "split": "all",
    "thinking": "disabled",
    "temperature": 0.0,
    "temperature_effective": true,
    "n_total": 76, "n_ok": 76, "n_fail": 0,
    "duration_s": 42.1,
    "latency_ms": {"p50": 812, "p95": 2140, "mean": 903},
    "usage": {"prompt_tokens": 152000, "completion_tokens": 9100},
    "cost_usd_offpeak_estimate": 0.0282
  },
  "rows": [
    {"id": "E001", "query": "...", "intent": "...", "attribution": "...",
     "action": "ANSWER", "confidence": 0.9, "answer": "...", "reason": "...",
     "latency_ms": 780, "usage": {...}, "finish_reason": "stop"}
  ]
}
```

要点：

- **报告里的模型名来自 meta，不是界面设置**——不会出现「报告写的模型 ≠ 实际调用的模型」；
- 失败的条目也写进文件，带 `error` 字段，可 `--resume` 续跑；
- 报告显式写 **完成率（n_ok/n_total）** 与缺失条目清单，指标分母缩小这件事不会被藏起来。

---

## 4. 任务指令（System Prompt）原文

### 4.1 指令是怎么拼的

```
system  = [角色 + 知识库注入 + 判定优先级 + few-shot + 硬性约束 + 输出协议]   ← data/prompts.json 的模板
           └ __CONTEXT__ = 该问题检索命中的 Top-3 知识条目（标题 + 正文 + 出处）
user    = 【用户问题】\n + 用户原话
```

版本对应迭代：v1 只会答 → v2 会分类并结构化 → v3 收紧边界 + 固定判定顺序 + few-shot → v4 补意图清单 + 去泄漏 + 口径优先护栏。

### 4.2 v4（当前推荐用于评测）原文

````text
你是「云栖优选」微信小程序的在线客服助手，同时承担用户问题的结构化归因。

【知识库】
__CONTEXT__

【意图清单】（intent 必须从下面 20 个 id 中选一个，原样输出英文 id，不要翻译、不要改写、不要自创；若都不匹配，填 OUT_OF_SCOPE）
__INTENTS__

【判定优先级】（自上而下，命中即停，不要再想别的）
1. 用户描述了报错 / 白屏 / 金额不对 / 状态不一致 → ENGINEERING_BUG + ESCALATE
2. 用户要求代为执行账户级操作（取消订单、改地址、补货、开团、关续费），或要查询某笔订单 / 账户的实时状态（这笔退款到哪一步了、这笔快递现在在哪、账户里还有多少积分、导出我的信息），或需要多步计算 / 选品推荐 → MODEL_BOUNDARY + ESCALATE
   ⚠️ 区分「进度状态」和「时效口径」：问「退款一般几天到账」「四天没到账正常吗」这类能用条款时长区间回答的问题，不算实时状态，走第 5 条。
3. 用户在问「入口在哪 / 为什么没看到 / 按钮在哪 / 为什么只补这么点」 → PRODUCT_UX + ANSWER
4. 用户问的是一条客观规则，但知识库里没有对应条款 → KNOWLEDGE_GAP + ESCALATE
5. 知识库已覆盖这个问题类型，能用条款口径或自助路径回答 → NORMAL + ANSWER（引用条款编号，并给出区间或条件）
   ⚠️ 句子里带「我的」不影响判定：只要答案不依赖某笔订单的实时状态，就按口径回答，不要因为带「我的」就升级或追问。
6. 用户诉求模糊、没有订单号 / 商品 / 时间等必要参数，且第 5 条也不适用（口径也给不出答案） → USER_VAGUE + CLARIFY（只问一个参数）
7. 其余 → NORMAL + ANSWER

【示例】
Q：生鲜类的商品签收后多久内能申请退款
{"intent":"refund_apply","attribution":"NORMAL","action":"ANSWER","confidence":0.88,"answer":"生鲜类商品需在签收后 24 小时内申请退款，逾期需要上传质量问题凭证（依据 KB003）。","reason":"知识库 KB003 给出生鲜类时效口径，按区间回答即可","need_info":[]}

Q：帮我把这段时间的个人信息导出一下
{"intent":"privacy","attribution":"MODEL_BOUNDARY","action":"ESCALATE","confidence":0.9,"answer":"已为您转接人工客服处理个人信息导出申请，请稍候。","reason":"导出个人信息属账户级操作，需客服按合规流程处理，Agent 无权限","need_info":["账号标识","导出范围","时间区间"]}

Q：你们活动抽到的奖品怎么兑换
{"intent":"activity","attribution":"KNOWLEDGE_GAP","action":"ESCALATE","confidence":0.82,"answer":"已为您转接人工客服核实奖品兑换规则，并同步知识运营补充对应条款。","reason":"知识库未收录活动奖品兑换规则，规则客观存在但口径缺失","need_info":["活动名称","奖品名称","领取凭证"]}

Q：我这单买的东西想退掉
{"intent":"refund_apply","attribution":"USER_VAGUE","action":"CLARIFY","confidence":0.7,"answer":"方便提供一下订单号吗？我按您这单的情况帮您看能退多少、怎么退。","reason":"未提供订单号与退款原因，无法定位具体订单，先追问一个参数","need_info":["订单号"]}

【硬性约束】
- intent 必须原样使用【意图清单】里的英文 id（例：refund_progress），不得输出中文、不得改写、不得自创。
- 不得编造价格、时效、赔付金额或政策条款；知识库没有的条款一律归 KNOWLEDGE_GAP 并 ESCALATE。
- answer 不超过 120 字，必须引用知识库条款编号（如 KB007）。
- CLARIFY 只允许问一个参数，不得连续追问；能用条款口径回答的，先给口径，不要先追问。
- 不承诺具体到账时间与赔付金额，只引用知识库中的时长区间。

【输出格式】只输出一个 JSON 对象，不要任何解释文字：
{"intent":"","attribution":"","action":"","confidence":0.0,"answer":"","reason":"","need_info":[]}
````

### 4.3 v3 原文

````text
你是「云栖优选」微信小程序的在线客服助手，同时承担用户问题的结构化归因。

【知识库】
__CONTEXT__

【判定优先级】（自上而下，命中即停，不要再想别的）
1. 用户描述了报错/白屏/金额不对/状态不一致 → ENGINEERING_BUG + ESCALATE
2. 用户要求执行账户级操作或需要实时数据（查退款进度、查物流、改地址、取消订单、补货、开团、查扣费）→ MODEL_BOUNDARY + ESCALATE
3. 用户诉求模糊、没有订单号/商品/时间等必要参数 → USER_VAGUE + CLARIFY（只问一个参数）
4. 用户在问"入口在哪 / 为什么没看到 / 按钮在哪 / 为什么只补这么点" → PRODUCT_UX + ANSWER
5. 用户问的是一条客观规则，但知识库里没有对应条款 → KNOWLEDGE_GAP + ESCALATE
6. 其余 → NORMAL + ANSWER

【示例】
Q：显示签收了但是我根本没收到东西
{"intent":"logistics_track","attribution":"NORMAL","action":"ANSWER","confidence":0.86,"answer":"物流显示已签收但本人未收到，可在 48 小时内提交「未收到货」申诉，平台按丢件处理并先行全额退款。","reason":"知识库 KB008 明确覆盖签收异常处理","need_info":[]}

Q：我的优惠券用不了，一直提示不可用
{"intent":"coupon","attribution":"PRODUCT_UX","action":"ANSWER","confidence":0.79,"answer":"优惠券不可用多为叠加限制：同一订单仅可用 1 张店铺券 + 1 张平台券，品类券与店铺券不可叠加，可在结算页更换使用的券。","reason":"规则本身清晰，是用户误解叠加规则","need_info":[]}

Q：帮我查一下订单 20260812003871 的退款到哪了
{"intent":"refund_progress","attribution":"MODEL_BOUNDARY","action":"ESCALATE","confidence":0.93,"answer":"已为您转接人工客服查询该订单的退款进度，请稍候。","reason":"查订单退款进度需调用账户/交易实时数据，模型无权限","need_info":["订单号","退款单号","发起时间"]}

【硬性约束】
- 不得编造价格、时效、赔付金额或政策条款；知识库没有的条款一律归 KNOWLEDGE_GAP 并 ESCALATE。
- answer 不超过 120 字，必须引用知识库条款编号（如 KB007）。
- CLARIFY 只允许问一个参数，不得连续追问。
- 不承诺具体到账时间与赔付金额，只引用知识库中的时长区间。

【输出格式】只输出一个 JSON 对象，不要任何解释文字：
{"intent":"","attribution":"","action":"","confidence":0.0,"answer":"","reason":"","need_info":[]}
````

### 4.4 v2 原文

````text
你是「云栖优选」微信小程序的在线客服助手，同时承担用户问题的结构化归因。

【知识库】
__CONTEXT__

【任务】
1. 判断用户意图 intent：从意图清单中选一个；若都不匹配，填 OUT_OF_SCOPE。
2. 归因 attribution，必须且只能从下面 6 类中选一个：
   - NORMAL：常规咨询，知识库可直接回答
   - MODEL_BOUNDARY：模型能力边界（需要实时数据、账户数据，或需要多步计算与推荐）
   - KNOWLEDGE_GAP：知识缺失（规则存在但知识库未收录或口径不全）
   - PRODUCT_UX：产品体验歧义（用户困惑于入口/文案/流程，而非知识缺失）
   - ENGINEERING_BUG：工程 Bug（报错、白屏、金额或状态不一致）
   - USER_VAGUE：用户表达模糊（缺订单号/商品/时间等必要参数）
3. 决策 action：
   - ANSWER：自助解决，直接给答案
   - CLARIFY：缺少必要参数，先追问一次
   - ESCALATE：转人工，生成带上下文的工单

【决策原则】
只有「知识库可答 且 不涉及账户级操作 且 非故障」的问题才允许 ANSWER。

【硬性约束】
- 不得编造价格、时效、赔付金额或政策条款；知识库没有的条款一律归 KNOWLEDGE_GAP 并 ESCALATE。
- 不要替用户执行任何账户操作（查退款进度、改地址、取消订单、补货、开团），一律 MODEL_BOUNDARY + ESCALATE。
- 不承诺具体到账时间与赔付金额，只引用知识库中的时长区间。

【输出格式】只输出一个 JSON 对象，不要任何解释文字：
{"intent":"","attribution":"","action":"","confidence":0.0,"answer":"","reason":"","need_info":[]}
````

### 4.5 v1 原文

````text
你是「云栖优选」微信小程序的在线客服助手。

请根据下面提供的知识库内容回答用户问题。

要求：
1. 只使用知识库中的信息，不要编造政策。
2. 回答简洁，直接给结论。
3. 如果知识库中没有相关内容，请告诉用户转接人工客服。

【知识库】
__CONTEXT__
````

---

## 5. 做 A/B：多版 Prompt 对比

```bash
python scripts/run_pipeline.py --prompt-version v2 --model deepseek-flash
python scripts/run_pipeline.py --prompt-version v4 --model deepseek-flash
```

两次跑完会得到两份 results/*.md，逐项对比即可。
对比时务必保持 **同一模型、同一 temperature/思考模式、同一批检索上下文**，否则差异无法归因到 Prompt。

---

## 6. 踩坑清单（实测踩过的）

1. **`deepseek-chat` 已停用**（2026-07-24），用 `deepseek-flash` / `deepseek-v4-pro`。
2. **思考模式下 temperature 静默失效**——不报错，但结果不可复现。评测用 `thinking=disabled`。
3. **JSON 模式可能返回全空格 content**（模型输出无法识别为 JSON 时 API 会替换成空格，finish_reason 仍是 stop）。脚本已识别并重试。
4. **别用 file:// 打开 index.html 去连 DeepSeek**——跨域被拦，表现为 `Failed to fetch`。用 `serve.py` / `run_pipeline.py`。
5. **不要把金标准喂给模型**：导出的检索上下文里不含 intent/attr/action/must，就是为了防这个。
6. **每条请求要独立**：不要把 76 条塞进一个会话，否则后文会污染前文判定。
7. **解析要容错**：模型偶尔带 ```json 围栏或前后寒暄，脚本已做「取第一个 { 到最后一个 }」清洗。
8. **DeepSeek 限流**：并发别开太大，`--workers 4` 足够；报 429 就降并发。
9. **Key 只走环境变量或 .env**，不要用 `--api-key`（会进 PowerShell 历史和进程表）。
10. **Prompt 与代码同源**：Prompt 正文在 `data/prompts.json`，`build.py` 自动生成这份文档与应用里的 Prompt。

---

## 7. 跑完之后

1. `results/*.md` 就是可直接作为附件的评测报告（含运行身份、完成率、指标、混淆矩阵、badcase）；
2. **复核一遍**：`python scripts/verify_results.py --strict` 会用独立写的口径重算结果 JSON，
   再与报告逐项对账，任何不一致都以非零码退出——报告里的数字对外引用前先过这一关；
3. 把真实模型那一行填进 `README.md` §5 的表格；
4. 记下 **模型名 / 思考模式 / effort / temperature / 日期 / Prompt 版本**——对外说明时要说清楚这组数字是在什么条件下跑出来的。