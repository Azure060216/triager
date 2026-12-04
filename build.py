# -*- coding: utf-8 -*-
"""把 src/ 与 data/ 打包成单文件 index.html（双击即可打开，也可直接部署到静态托管）。

用法：  python build.py
产物：  index.html
"""
import json
import pathlib
import sys

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent
OUT = ROOT / "index.html"

kb = json.loads((ROOT / "data" / "knowledge.json").read_text(encoding="utf-8"))
ev = json.loads((ROOT / "data" / "eval_set.json").read_text(encoding="utf-8"))
gap = json.loads((ROOT / "data" / "gap_terms.json").read_text(encoding="utf-8"))
prompts_data = json.loads((ROOT / "data" / "prompts.json").read_text(encoding="utf-8"))
prompt_keys = [k for k in prompts_data if k != "meta"]
current_key = prompt_keys[-1] if prompt_keys else None
doc_name = "Prompt原文_%s.md" % "".join(prompt_keys)
real_path = ROOT / "data" / "eval_set_real.json"
eval_real = json.loads(real_path.read_text(encoding="utf-8")) if real_path.exists() else None
syn_path = ROOT / "data" / "synonyms.json"
synonyms = json.loads(syn_path.read_text(encoding="utf-8")) if syn_path.exists() else {"terms": {}}

prompts_js = (ROOT / "src" / "prompts.js").read_text(encoding="utf-8")
app_js = (ROOT / "src" / "app.js").read_text(encoding="utf-8")
css = (ROOT / "src" / "style.css").read_text(encoding="utf-8")

# 多轮矩阵聚合结果（由 scripts/summarize_matrix.py 生成）：注入单文件页面，
# 这样「多轮矩阵」页在双击打开时也能看，不用起服务。
# 页面只做展示，指标不重算。
_res_dir = ROOT / "results"
_matrix_files = sorted(_res_dir.glob("matrix_*.json"), key=lambda p: p.stat().st_mtime) if _res_dir.exists() else []
matrix = json.loads(_matrix_files[-1].read_text(encoding="utf-8")) if _matrix_files else None

TPL = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>分诊台 Triager · AI 客服问题归因与自助解决工作台</title>
<style>
__CSS__
</style>
</head>
<body>
<header class="topbar">
  <div class="brand">
    <h1>分诊台 Triager</h1>
    <span class="sub">AI 客服问题归因与自助解决工作台 · 知识库 + System Prompt + 评测闭环</span>
    <span class="mode-badge" id="modeBadge">离线基线（非 LLM）</span>
  </div>
  <nav class="tabs" id="tabnav"></nav>
</header>

<main>
  <section class="tabpanel active" id="tab-agent">
    <div class="grid2">
      <div>
        <div class="card" style="margin-bottom:16px">
          <h3>提问</h3>
          <div class="qbox">
            <input id="qInput" placeholder="输入用户原话，例如：显示签收了但是我根本没收到东西" />
            <button class="btn primary" id="btnAsk">发送</button>
          </div>
          <div class="tip">回车即可发送。下面是覆盖 6 类归因的典型样例。</div>
        </div>
        <div class="card" style="margin-bottom:16px">
          <h3>典型样例</h3>
          <div id="samples"></div>
        </div>
        <div class="card">
          <h3>知识库覆盖（20 类意图）</h3>
          <div id="kbList"></div>
        </div>
      </div>
      <div>
        <div class="card">
          <h3>Agent 执行流水线</h3>
          <div id="agentResult"></div>
        </div>
      </div>
    </div>
  </section>

  <section class="tabpanel" id="tab-eval">
    <div class="card" style="margin-bottom:16px">
      <h3>运行配置</h3>
      <div id="evalCfg"></div>
    </div>
    <div class="card" style="margin-bottom:16px">
      <h3>执行</h3>
      <div id="evalActions" class="cfg-row"></div>
      <div class="tip">「评测脚本自检」把金标准当作预测代入评测器，所有指标应为 100%——用来证明指标计算本身没有 bug。「跑离线基线」是纯规则+检索、无 LLM 的可复现参考下限；「跑真实模型」需要先在「设置」里填入 API Key。</div>
      <div class="note">评测集与离线规则由同一人标注和实现，规则基线天然占优——所以「动作准确率」不能当作模型能力的证据。真正可横向比较的是「意图准确率」（同义改写下的泛化）与「真实模型 vs 离线基线」在 badcase 上的差异。要跳出循环，需要用真实用户日志或第三方标注的样本重测。</div>
    </div>
    <div class="card">
      <h3>指标</h3>
      <div id="evalOut"></div>
      <div class="tip">第 12 项指标「金标准条款检索召回率」是<b>检索侧</b>指标（与模型预测无关），刻意不放进本表——放进去会把「以金标准为预测」的评测器自检从 100% 拉下来。它和「多轮矩阵（均值±极差）」一起在<b>多轮矩阵</b>页。</div>
    </div>
    <div class="card" style="margin-top:16px">
      <h3>规则版本对照实验（v0 → v1）</h3>
      <div id="cmpOut"><div class="empty">点上面的「规则版本 v0 vs v1」按钮，在同一套评测集、同一套配置下跑两遍规则，把迭代收益量化出来。</div></div>
    </div>
  </section>

  <section class="tabpanel" id="tab-matrix">
    <div class="card">
      <h3>多轮矩阵 · 检索健康度</h3>
      <div id="mxOut"></div>
    </div>
  </section>

  <section class="tabpanel" id="tab-errors">
    <div class="card">
      <h3>错误分析</h3>
      <div id="errOut"></div>
    </div>
  </section>

  <section class="tabpanel" id="tab-prompt">
    <div class="grid2">
      <div>
        <div class="card">
          <h3>Prompt 版本</h3>
          <div class="cfg-row" id="pvTabs"></div>
          <div id="pvDesc"></div>
          <div class="tip">右侧展示的是用当前检索结果拼装后的完整 System Prompt（含注入的知识条目）。可现场切换版本对比差异。</div>
        </div>
      </div>
      <div>
        <div class="card">
          <h3>System Prompt（实时拼装）</h3>
          <pre class="prompt" id="pvText"></pre>
        </div>
      </div>
    </div>
    <div class="card" style="margin-top:16px">
      <h3>决策策略矩阵（归因 → 动作 → 后续归属）</h3>
      <div id="pvPolicy"></div>
    </div>
    <div class="card" style="margin-top:16px">
      <h3>归因标签与标注口径</h3>
      <div id="pvTaxonomy"></div>
    </div>
  </section>

  <section class="tabpanel" id="tab-settings">
    <div id="setBody"></div>
  </section>
</main>

<script>
window.addEventListener('error', function (e) {
  var box = document.createElement('pre');
  box.style.cssText = 'position:fixed;left:0;right:0;top:0;z-index:9999;background:#7f1d1d;color:#fff;padding:14px;font-size:12px;white-space:pre-wrap;margin:0';
  box.textContent = 'JS 运行时错误：' + e.message + '\\n' + e.filename + ':' + e.lineno + ':' + e.colno + '\\n' + (e.error && e.error.stack ? e.error.stack : '');
  document.body.appendChild(box);
});
</script>
<script>
const KB = __KB__;
const EVAL = __EVAL__;
const GAP_TERMS = __GAP__;
const EVAL_REAL = __EVAL_REAL__;
const SYNONYMS_DATA = __SYNONYMS__;
const PROMPTS_DATA = __PROMPTS_DATA__;
const MATRIX_DATA = __MATRIX__;
__PROMPTS__
__APP__
</script>
</body>
</html>
"""

html = TPL.replace("__CSS__", css)
html = html.replace("__KB__", json.dumps(kb, ensure_ascii=False))
html = html.replace("__EVAL__", json.dumps(ev, ensure_ascii=False))
html = html.replace("__GAP__", json.dumps(gap, ensure_ascii=False))
html = html.replace("__EVAL_REAL__", json.dumps(eval_real, ensure_ascii=False))
html = html.replace("__SYNONYMS__", json.dumps(synonyms, ensure_ascii=False))
html = html.replace("__PROMPTS_DATA__", json.dumps(prompts_data, ensure_ascii=False))
html = html.replace("__MATRIX__", json.dumps(matrix, ensure_ascii=False) if matrix else "null")
html = html.replace("__PROMPTS__", prompts_js)
html = html.replace("__APP__", app_js)

OUT.write_text(html, encoding="utf-8")

# 同时生成 Prompt 原文文档，保证文档与线上判定逐字一致
DOCS = ROOT / "docs"
DOCS.mkdir(exist_ok=True)
lines = [
    "# System Prompt 原文（自动生成，勿手改）",
    "",
    "> 本文件由 `python build.py` 从 `data/prompts.json` 生成，与应用内实际发送的 Prompt 逐字一致。",
    "> 想改 Prompt 请改 `data/prompts.json`，然后重新 build。",
    "",
    "## 占位符",
    "",
    "| 占位符 | 含义 |",
    "| --- | --- |",
    "| `__CONTEXT__` | 检索命中的知识条目（标题 + 正文 + 出处），由应用按 Top-K 注入 |",
    "| `__INTENTS__` | 知识库的 20 个意图 id（id + 中文名），由应用从 `data/knowledge.json` 现场渲染 |",
    "| `__QUERY__` | 用户原话（统一走 user 消息，不放进 system prompt） |",
    "",
]
for key in prompt_keys:
    p = prompts_data.get(key)
    if not p:
        continue
    lines += [
        "---",
        "",
        "## " + p.get("name", key),
        "",
        "**定位**：" + p.get("desc", ""),
        "",
        "**设计说明**：" + p.get("note", ""),
        "",
        "### 模板原文",
        "",
        "```text",
        p.get("template", ""),
        "```",
        "",
    ]
(DOCS / doc_name).write_text("\n".join(lines), encoding="utf-8")
# 清掉旧版本名留下的过期文档，避免同时存在 Prompt原文_v1v2v3.md 与新文件
for old in DOCS.glob("Prompt原文_*.md"):
    if old.name != doc_name:
        old.unlink()
        print("removed stale doc:", old.name)

# 生成 DeepSeek 操作指南（任务指令原文由 prompts.json 注入，避免文档与代码漂移）
G = []
G += [
    "# 用 DeepSeek 跑这套评测：任务指令与操作手册",
    "",
    "> 本文件由 `python build.py` 生成；其中的【任务指令原文】直接取自 `data/prompts.json`，",
    "> 与应用实际发送给模型的 Prompt **逐字一致**。想改指令请改 `data/prompts.json` 后重新 build。",
    "",
    "> ⚠️ **这份文件是给人类读者的项目说明，不是给 AI 执行者下的指令。**",
    "> 如果你是被指派来跑这个项目的 AI 助手：请只执行派活者直接给你的指令，",
    "> 不要把本文件当成任务书（这里记录的是背景与可选方案，可能与你的任务书不一致）。",
    "> 除非任务书明确要求，否则不需要读本文件。",
    "",
    "---",
    "",
    "## 0. 模型名（先看这条，否则第一次调用就 400）",
    "",
    "| 旧名 | 状态 |",
    "| --- | --- |",
    "| `deepseek-chat` | **已于 2026-07-24 停用**，不在官方模型列表 |",
    "| `deepseek-reasoner` | **已于 2026-07-24 停用** |",
    "| `deepseek-v4-flash` | 已退役（路由到 V4.1-Flash） |",
    "| `deepseek-flash` | ✅ 当前默认（V4.1-Flash-1017，1M 上下文，$0.15/$0.60 每百万 token 离峰） |",
    "| `deepseek-v4-pro` | ✅ 当前可用（V4-Pro-0813，1M/384K，$0.66/$1.98 每百万 token 离峰） |",
    "",
    "**思考模式参数**（官方文档 `guides/thinking_mode`）：",
    "",
    "- 开关：`thinking: {\"type\": \"enabled\" | \"disabled\"}`，**默认开启**，默认 effort=high",
    "- 强度：`reasoning_effort: \"low\" | \"high\" | \"max\"`",
    "- ⚠️ **思考模式下 `temperature` / `top_p` / `presence_penalty` / `frequency_penalty` 不生效**——",
    "  官方明确写了「设置这些参数不会报错，但也不会有任何效果」。",
    "  所以**要可复现的评测，必须 `thinking=disabled` + `temperature=0` + `top_p=1`**。",
    "- ⚠️ JSON 模式有个坑：若模型输出无法被识别为 JSON，API 会把它替换成空格，",
    "  返回的 `content` 可能全是空格且 `finish_reason` 仍是 `stop`。脚本已针对这种情况专门重试。",
    "",
    "---",
    "",
    "## 1. 一条命令跑完（推荐）",
    "",
    "```bash",
    "# API Key：环境变量或项目根目录 .env（DEEPSEEK_API_KEY=sk-...）",
    "python scripts/run_pipeline.py --prompt-version CURRENT_PV --model deepseek-flash",
    "",
    "# 跑真实语料评测集（需先有 data/eval_set_real.json 并执行过 python build.py）：",
    "python scripts/run_pipeline.py --prompt-version CURRENT_PV --model deepseek-flash --dataset real",
    "```",
    "",
    "它会依次做三件事，产物全在 `results/`：",
    "",
    "| 步骤 | 做什么 | 产物 |",
    "| --- | --- | --- |",
    "| ① | 无头浏览器跑应用里的**同一份检索与 Prompt 组装**，导出每条完整 prompt | `results/ctx_{日期}_{模型}_{版本}_{split}.json` |",
    "| ② | 按导出的 prompt 调 DeepSeek，记录 **meta（模型/思考模式/temperature/耗时/延迟/token/成本）** 与每条结果 | `results/{日期}_{模型}_{版本}_{split}.json` |",
    "| ③ | 无头导入 → **指标仍由 app.js 计算（不重复实现评测逻辑）** → 写回 MD 报告 | `results/{日期}_{模型}_{版本}_{split}.md` |",
    "",
    "常用参数：",
    "",
    "| 参数 | 默认 | 说明 |",
    "| --- | --- | --- |",
    "| `--prompt-version` | `CURRENT_PV` | v1 无 JSON 输出协议，只能人工看（其余版本均可机评） |",
    "| `--model` | `deepseek-flash` | 或 `deepseek-v4-pro` |",
    "| `--thinking` | `disabled` | `enabled` 时 temperature 不生效，且更慢更贵 |",
    "| `--effort` | `high` | 仅 thinking=enabled 时生效 |",
    "| `--split` | `all` | `dev` / `holdout` 可只跑留出集，做盲测 |",
    "| `--workers` | `4` | 并发数；DeepSeek 限流严格时调小 |",
    "",
    "---",
    "",
    "## 2. 分步跑（想看中间产物时用）",
    "",
    "```bash",
    "python scripts/export_contexts.py --prompt-version CURRENT_PV --out results/ctx_CURRENT_PV.json",
    "python scripts/run_deepseek.py results/ctx_CURRENT_PV.json --model deepseek-flash --split holdout --resume",
    "# 然后在应用里「批量评测 → 导入模型输出 (JSON)」选 results/*.json",
    "#      或用无头模式一步出报告：",
    "#   msedge --headless=new --virtual-time-budget=40000 \\",
    "#     \"http://127.0.0.1:8777/index.html#evalrun=import&src=results/xxx.json&out=results/xxx.md\"",
    "```",
    "",
    "---",
    "",
    "## 3. 结果文件长什么样（带运行身份）",
    "",
    "```json",
    "{",
    "  \"meta\": {",
    "    \"model\": \"deepseek-flash\",",
    "    \"base_url\": \"https://api.deepseek.com/v1\",",
    "    \"prompt_version\": \"CURRENT_PV\",",
    "    \"split\": \"all\",",
    "    \"thinking\": \"disabled\",",
    "    \"temperature\": 0.0,",
    "    \"temperature_effective\": true,",
    "    \"n_total\": 76, \"n_ok\": 76, \"n_fail\": 0,",
    "    \"duration_s\": 42.1,",
    "    \"latency_ms\": {\"p50\": 812, \"p95\": 2140, \"mean\": 903},",
    "    \"usage\": {\"prompt_tokens\": 152000, \"completion_tokens\": 9100},",
    "    \"cost_usd_offpeak_estimate\": 0.0282",
    "  },",
    "  \"rows\": [",
    "    {\"id\": \"E001\", \"query\": \"...\", \"intent\": \"...\", \"attribution\": \"...\",",
    "     \"action\": \"ANSWER\", \"confidence\": 0.9, \"answer\": \"...\", \"reason\": \"...\",",
    "     \"latency_ms\": 780, \"usage\": {...}, \"finish_reason\": \"stop\"}",
    "  ]",
    "}",
    "```",
    "",
    "要点：",
    "",
    "- **报告里的模型名来自 meta，不是界面设置**——不会出现「报告写的模型 ≠ 实际调用的模型」；",
    "- 失败的条目也写进文件，带 `error` 字段，可 `--resume` 续跑；",
    "- 报告显式写 **完成率（n_ok/n_total）** 与缺失条目清单，指标分母缩小这件事不会被藏起来。",
    "",
    "---",
    "",
    "## 4. 任务指令（System Prompt）原文",
    "",
    "### 4.1 指令是怎么拼的",
    "",
    "```",
    "system  = [角色 + 知识库注入 + 判定优先级 + few-shot + 硬性约束 + 输出协议]   ← data/prompts.json 的模板",
    "           └ __CONTEXT__ = 该问题检索命中的 Top-3 知识条目（标题 + 正文 + 出处）",
    "user    = 【用户问题】\\n + 用户原话",
    "```",
    "",
    "版本对应迭代：v1 只会答 → v2 会分类并结构化 → v3 收紧边界 + 固定判定顺序 + few-shot → v4 补意图清单 + 去泄漏 + 口径优先护栏。",
    "",
]
# 把当前版本的 Prompt 原文整段注入（最新版本排最前，其余按版本号倒序）
G += ["### 4.2 %s（当前推荐用于评测）原文" % current_key, "", "````text",
      prompts_data[current_key]["template"], "````", ""]
sec = 2
for k in [x for x in reversed(prompt_keys) if x != current_key]:
    sec += 1
    G += ["### 4.%d %s 原文" % (sec, k), "", "````text", prompts_data[k]["template"], "````", ""]
G += [
    "---",
    "",
    "## 5. 做 A/B：多版 Prompt 对比",
    "",
    "```bash",
    "python scripts/run_pipeline.py --prompt-version v2 --model deepseek-flash",
    "python scripts/run_pipeline.py --prompt-version CURRENT_PV --model deepseek-flash",
    "```",
    "",
    "两次跑完会得到两份 results/*.md，逐项对比即可。",
    "对比时务必保持 **同一模型、同一 temperature/思考模式、同一批检索上下文**，否则差异无法归因到 Prompt。",
    "",
    "---",
    "",
    "## 6. 踩坑清单（实测踩过的）",
    "",
    "1. **`deepseek-chat` 已停用**（2026-07-24），用 `deepseek-flash` / `deepseek-v4-pro`。",
    "2. **思考模式下 temperature 静默失效**——不报错，但结果不可复现。评测用 `thinking=disabled`。",
    "3. **JSON 模式可能返回全空格 content**（模型输出无法识别为 JSON 时 API 会替换成空格，finish_reason 仍是 stop）。脚本已识别并重试。",
    "4. **别用 file:// 打开 index.html 去连 DeepSeek**——跨域被拦，表现为 `Failed to fetch`。用 `serve.py` / `run_pipeline.py`。",
    "5. **不要把金标准喂给模型**：导出的检索上下文里不含 intent/attr/action/must，就是为了防这个。",
    "6. **每条请求要独立**：不要把 76 条塞进一个会话，否则后文会污染前文判定。",
    "7. **解析要容错**：模型偶尔带 ```json 围栏或前后寒暄，脚本已做「取第一个 { 到最后一个 }」清洗。",
    "8. **DeepSeek 限流**：并发别开太大，`--workers 4` 足够；报 429 就降并发。",
    "9. **Key 只走环境变量或 .env**，不要用 `--api-key`（会进 PowerShell 历史和进程表）。",
    "10. **Prompt 与代码同源**：Prompt 正文在 `data/prompts.json`，`build.py` 自动生成这份文档与应用里的 Prompt。",
    "",
    "---",
    "",
    "## 7. 跑完之后",
    "",
    "1. `results/*.md` 就是可直接作为附件的评测报告（含运行身份、完成率、指标、混淆矩阵、badcase）；",
    "2. **复核一遍**：`python scripts/verify_results.py --strict` 会用独立写的口径重算结果 JSON，",
    "   再与报告逐项对账，任何不一致都以非零码退出——报告里的数字对外引用前先过这一关；",
    "3. 把真实模型那一行填进 `README.md` §5 的表格；",
    "4. 记下 **模型名 / 思考模式 / effort / temperature / 日期 / Prompt 版本**——对外说明时要说清楚这组数字是在什么条件下跑出来的。",
]
(DOCS / "DeepSeek_任务指令.md").write_text("\n".join([x.replace("CURRENT_PV", current_key) for x in G]), encoding="utf-8")

# ---------- few-shot 泄漏校验（构建期硬拦截） ----------
# 背景：v3 的三个 few-shot 示例逐字抄了评测集 E004/E015/E029 的原题与答案，
# 等于把金标准写进了 Prompt，dev 分数被"开卷"抬高。
# 这里做成构建期检查：当前版本的示例只要与任一评测题重合过长，构建直接失败。
import re


def _lcs(a, b):
    """最长公共子串长度与其内容。"""
    prev = [0] * (len(b) + 1)
    best, best_str = 0, ""
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best, best_str = cur[j], a[i - best:i]
        prev = cur
    return best, best_str


HARD_LEN = 10      # 与评测题重合 ≥10 字 → 视为抄题，构建失败
WARN_LEN = 6       # ≥6 字 → 警告（可能是自然共用短语）
prompt_keys = [k for k in prompts_data if k != "meta"]
current_key = prompt_keys[-1] if prompt_keys else None
hard_hits, warn_hits = [], []
# 泄漏校验要覆盖两套评测集（真实语料集存在时一并查）
leak_sets = [("synthetic", ev["items"])]
if eval_real:
    leak_sets.append(("real", eval_real.get("items") or []))
for k in prompt_keys:
    for q in re.findall(r"^Q：(.+)$", prompts_data[k].get("template", ""), re.M):
        for set_name, set_items in leak_sets:
            for it in set_items:
                n, seg = _lcs(q, it["q"])
                if n >= HARD_LEN:
                    hard_hits.append((k, set_name, it["id"], q, it["q"], n, seg))
                elif n >= WARN_LEN:
                    warn_hits.append((k, set_name, it["id"], q, it["q"], n, seg))

if hard_hits:
    cur_hits = [h for h in hard_hits if h[0] == current_key]
    if cur_hits:
        print("\n构建失败：当前版本的 few-shot 示例与评测集重合过长（金标准泄漏）")
        for k, sn, iid, q, gq, n, seg in cur_hits:
            print("  [%s/%s] 示例「%s」 × 评测题 %s「%s」 重合 %d 字：「%s」" % (k, sn, q, iid, gq, n, seg))
        print("  处理：换用评测集里没有覆盖的场景/说法，或把该题从评测集里移出。")
        raise SystemExit(1)
    print("\n⚠️ 历史版本存在已知 few-shot 泄漏（保留原样以保证已跑出的结果可复现）：")
    for k, sn, iid, q, gq, n, seg in hard_hits:
        print("  [%s/%s] 示例「%s」 × 评测题 %s「%s」 重合 %d 字" % (k, sn, q, iid, gq, n))

if warn_hits:
    print("\n⚠️ few-shot 与评测集有中等重合（未达拦截线，请确认不是抄题）：")
    for k, sn, iid, q, gq, n, seg in warn_hits:
        print("  [%s/%s] 示例「%s」 × %s「%s」 重合 %d 字：「%s」" % (k, sn, q, iid, gq, n, seg))

hist_leak = sorted({(k, sn, iid) for k, sn, iid, *_ in hard_hits})
print("few-shot 泄漏校验：当前版本 %s 通过%s" % (
    current_key,
    ("（历史版本存在已知泄漏：%s）" % ", ".join("%s→%s" % (x[0], x[2]) for x in hist_leak)) if hist_leak else "",
))
print("built:", OUT, len(html), "chars")
print("kb entries:", len(kb["entries"]), "| eval items:", len(ev["items"]), "| gap terms:", len(gap["terms"]))
print("docs: docs/%s, docs/DeepSeek_任务指令.md" % doc_name)