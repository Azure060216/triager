# -*- coding: utf-8 -*-
"""给新增的真实语料条目打金标准（intent / 归因 / 动作 / must / hard）。

为什么要有这一步
----------------
真实语料评测集的定位是「验证结论在真实口语上是否成立」，它的金标准由 AI 标注 +
本人做机械修正（可信度低于本人标注的合成集）。新增语料必须走同一条路，否则两批
条目的标注口径不一致，跨批次比较就失去意义。

本脚本做的事
------------
1) 把知识库 41 条条款 + 20 个意图 + 6 类归因定义 + attr→action 矩阵 + must 口径
   一起塞进 system prompt，让标注方按**项目自己的口径**标，而不是按通用直觉标
2) 输出 JSON：{id, intent, attr, action, must[], hard, note}
3) 调用 DeepSeek（thinking=disabled + temperature=0 + top_p=1，与评测同配置）
4) 逐条做机械校验，**校验不过的直接标 fail，不进评测集**
5) --dry-run 只打 Prompt 不调模型

must 口径（与 scripts/fix_real_must.py 一致）
  - ANSWER  ：每个词必须**逐字**出现在某条条款 content 里（条款原文词）
  - ESCALATE：must = 转人工工单字段词（如 订单号 / 人工 / 报错码 / 商品ID / 会员ID）
  - CLARIFY ：must = 要追问的那一个参数（订单号 / 收货地址 / 投诉事项 等）

用法：
  python scripts/label_real_items.py --in data/eval_set_real_new_candidates.json \
      --out data/eval_set_real_new_labeled.json [--dry-run]
"""
import argparse
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
KB = json.loads((ROOT / "data" / "knowledge.json").read_text(encoding="utf-8"))
ALL_CONTENT = "\n".join(e["content"] for e in KB["entries"])
BASE = os.environ.get("DEEPSEEK_BASE", "https://api.deepseek.com/v1")
MODEL = os.environ.get("LABEL_MODEL", "deepseek-flash")

ATTRS = {
    "NORMAL": "知识库条款可直接回答，且不涉及账户操作与故障。",
    "MODEL_BOUNDARY": "需要实时数据（物流/退款进度/库存）、账户级操作（取消/改地址/开团），"
                      "或需要多步计算与选品推荐。",
    "KNOWLEDGE_GAP": "问的是一条客观规则，但知识库没有对应条款或口径不全；不能靠推测回答。",
    "PRODUCT_UX": "规则本身说得清，用户卡在入口找不到、按钮在哪、或误解了规则表述。",
    "ENGINEERING_BUG": "出现报错、白屏、重复扣款、金额算错、状态不一致等可复现故障。",
    "USER_VAGUE": "缺少订单号/商品/时间/地址等必要参数，无法开始处理。",
}
ACTION_BY_ATTR = {
    "NORMAL": "ANSWER", "PRODUCT_UX": "ANSWER", "USER_VAGUE": "CLARIFY",
    "MODEL_BOUNDARY": "ESCALATE", "KNOWLEDGE_GAP": "ESCALATE", "ENGINEERING_BUG": "ESCALATE",
}
FIELD_WORDS = {
    "人工", "订单号", "商品ID", "会员ID", "报错码", "支付流水号", "手机号", "手机型号",
    "微信/小程序版本", "商品链接", "拼团订单号", "是否就医", "收货地址", "门店",
    "投诉事项", "用户原始问题", "批次", "有效期", "状态", "核销", "订单号",
}


def build_system():
    intents = "\n".join("  %s = %s" % (i["id"], i.get("name", "")) for i in KB["intents"])
    clauses = "\n".join("[%s] %s" % (e["id"], e["content"]) for e in KB["entries"])
    attrs = "\n".join("  %s：%s" % (k, v) for k, v in ATTRS.items())
    matrix = "\n".join("  %s → %s" % (k, v) for k, v in ACTION_BY_ATTR.items())
    return """你是 AI 客服分诊系统的**金标准标注员**。我会给你一条真实用户的投诉原话，
请按下面这个项目自己的口径标注它。你的标注会作为评测的"标准答案"，所以宁可保守，不要脑补。

## 1. 意图清单（只能从中选一个）
%s

## 2. 归因分类（6 类，只能选一个）
%s

## 3. 归因 → 动作（决策策略矩阵，必须严格遵守）
%s

动作含义：
- ANSWER  ：知识库有明确口径，直接答给用户
- ESCALATE：转人工，转接时必须收集工单字段
- CLARIFY ：信息不足，只追问一个必要参数

## 4. 知识库条款全集（must 词只能从这里逐字取）
%s

## 5. must 字段口径（最容易标错的地方，严格照做）
- action=ANSWER   → must 里每个词必须**逐字**出现在上面某条条款的正文里（如 "24 小时"、"7 日"、"申请售后"）。
                     绝对不许写用户原话里的词（如"发霉"、"口味"）——那些是用户诉求，不是知识库口径。
- action=ESCALATE → must = 转人工工单要收集的字段名，只能取：%s
- action=CLARIFY  → must = 要追问的那一个参数，只能取：订单号 / 收货地址 / 投诉事项 / 商品ID / 门店
- must 至少 1 个词，最多 3 个词。

## 6. hard 字段
- action=ANSWER  → hard = false（能答就不难）
- 其他动作        → hard = true（需要升级、澄清、或口径缺失才算难）

## 7. 三条最容易标错的判定纪律（务必遵守）

**(1) 没有订单号 ≠ USER_VAGUE。**
只要用户已经说清了诉求（要退款、要退货、要维修、要赔差价、要查物流、要开发票……），
就按诉求去判意图与归因，不要因为"没给订单号"就判 USER_VAGUE。
USER_VAGUE 只用于**用户完全没说出想干什么**的情况（例如只说"我要退款"、"收到的商品好像不对"、
"你们怎么回事"），此时追问的也应该是"订单号"这类基础参数。

**(2) 知识库条款能覆盖的，要判 NORMAL/ANSWER，不要判 MODEL_BOUNDARY。**
典型可答例子：
  · "说好 48 小时发货，到现在还没发" → 有超时未发货赔付条款，可答
  · "衣服有质量问题，想退货退款" → 有质量问题认定与凭证、售后时效条款，可答
  · "签收后降价了能补差价吗" → 有价保规则条款，可答
  · "退款一般几天到账" → 有退款到账时长条款，可答
判 MODEL_BOUNDARY 的典型是：查实时状态（退款进度、库存、账户等级）、账户级操作（取消订单、
改地址、注销）、多步计算（把多张订单的差价逐单算出来求和）、以及**知识库压根没有对应条款**的问题。

**(3) 知识库没有条款的客观规则问题 → KNOWLEDGE_GAP / ESCALATE。**
典型：售假要"退一赔三"、虚假宣传功效、平台判罚申诉、监管投诉、预售定金赔付以外的额外补偿等。
这类不是模型"不会答"，而是知识库没写，必须转人工，不要硬套某条条款。

## 8. 参考样例（同一项目里已定稿的标注，新标的条目请与它们保持同口径）

%s

## 9. note 字段
一句话写清"依据哪条条款/哪种缺口"，不要复述原话。

## 10. 输出格式（只输出一个 JSON 对象，不要任何解释）
{"items": [{"id": "R0001", "intent": "...", "attr": "...", "action": "...",
            "must": ["..."], "hard": false, "note": "..."}]}
""" % (intents, attrs, matrix, clauses, "、".join(sorted(FIELD_WORDS)), build_fewshot())


def build_fewshot():
    """用已有真实集里每种归因各取一条当 few-shot —— 保证新旧条目同口径。"""
    p = ROOT / "data" / "eval_set_real.json"
    if not p.exists():
        return "（无既有标注可参考）"
    items = json.loads(p.read_text(encoding="utf-8"))["items"]
    seen, out = set(), []
    for it in items:
        a = it["attr"]
        if a in seen:
            continue
        seen.add(a)
        out.append(it)
    lines = []
    for it in out:
        lines.append("原话：%s" % it["q"])
        lines.append("标注：intent=%s attr=%s action=%s hard=%s must=%s" % (
            it["intent"], it["attr"], it["action"],
            "true" if it["hard"] else "false", it["must"]))
        lines.append("理由：%s" % it["note"])
        lines.append("")
    return "\n".join(lines)



def call(system, user, retries=3):
    body = {
        "model": MODEL,
        "max_tokens": 2000,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "response_format": {"type": "json_object"},
        "thinking": {"type": "disabled"},
        "temperature": 0,
        "top_p": 1,
    }
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        BASE.rstrip("/") + "/chat/completions", data=data,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"]},
        method="POST")
    last = None
    for _ in range(retries):
        try:
            raw = urllib.request.urlopen(req, timeout=120).read().decode("utf-8")
            content = json.loads(raw)["choices"][0]["message"]["content"]
            if not content or not content.strip():
                last = "empty content"
                time.sleep(1.5)
                continue
            return content
        except Exception as e:  # noqa: BLE001
            last = repr(e)[:200]
            time.sleep(2)
    raise RuntimeError("call failed: %s" % last)


def parse_items(content):
    c = content.strip()
    if c.startswith("```"):
        c = c.split("```")[1]
        if c.startswith("json"):
            c = c[4:]
    i, j = c.find("{"), c.rfind("}")
    return json.loads(c[i:j + 1])


def validate(it):
    """机械校验；返回 (ok, reason)。"""
    if it.get("intent") not in [x["id"] for x in KB["intents"]] + ["OUT_OF_SCOPE"]:
        return False, "intent 非法"
    if it.get("attr") not in ATTRS:
        return False, "attr 非法"
    if ACTION_BY_ATTR.get(it["attr"]) != it.get("action"):
        return False, "action 与归因不符（%s/%s）" % (it.get("attr"), it.get("action"))
    must = it.get("must") or []
    if not (1 <= len(must) <= 3):
        return False, "must 词数应为 1~3"
    if it["action"] == "ANSWER":
        bad = [w for w in must if w not in ALL_CONTENT]
        if bad:
            return False, "ANSWER 的 must 不是条款原文词：%s" % bad
        if it.get("hard") is not False:
            return False, "ANSWER 的 hard 必须为 false"
    elif it["action"] == "ESCALATE":
        bad = [w for w in must if w not in FIELD_WORDS]
        if bad:
            return False, "ESCALATE 的 must 不是工单字段词：%s" % bad
        if it.get("hard") is not True:
            return False, "ESCALATE 的 hard 必须为 true"
    else:  # CLARIFY
        ok = {"订单号", "收货地址", "投诉事项", "商品ID", "门店"}
        bad = [w for w in must if w not in ok]
        if bad:
            return False, "CLARIFY 的 must 不是可追问参数：%s" % bad
        if it.get("hard") is not True:
            return False, "CLARIFY 的 hard 必须为 true"
    if not (it.get("note") or "").strip():
        return False, "note 为空"
    return True, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", required=True)
    ap.add_argument("--out", dest="out", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    system = build_system()
    if args.dry_run:
        print(system)
        return

    items = json.loads((ROOT / args.inp).read_text(encoding="utf-8"))
    if isinstance(items, dict):
        items = items["items"]
    print("待标注 %d 条，模型 %s" % (len(items), MODEL), flush=True)

    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        envf = ROOT / ".env"
        if envf.exists():
            for line in envf.read_text(encoding="utf-8").splitlines():
                if line.strip().startswith("DEEPSEEK_API_KEY="):
                    key = line.split("=", 1)[1].strip().strip('"').strip("'")
        if not key:
            print("缺少 DEEPSEEK_API_KEY", file=sys.stderr)
            sys.exit(2)

    def one(it):
        user = "【投诉原话】\n%s\n\n【投诉对象】%s\n【投诉分类标签】%s\n\n请标注这条，输出上面要求的 JSON。" % (
            it["text"], it.get("merchant", ""), it.get("tags", ""))
        try:
            content = call(system, user)
            got = parse_items(content)
            got = got.get("items") or []
            if len(got) != 1:
                return {"id": it["id"], "ok": False, "reason": "返回条目数 != 1", "raw": content[:300]}
            g = got[0]
            g["id"] = it["id"]
            ok, reason = validate(g)
            g["_source_text"] = it["text"]
            g["_source_url"] = it.get("url", "")
            g["_category"] = it.get("category", "")
            return {"id": it["id"], "ok": ok, "reason": reason, "item": g}
        except Exception as e:  # noqa: BLE001
            return {"id": it["id"], "ok": False, "reason": "调用失败 %s" % repr(e)[:160]}

    res = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for i, r in enumerate(ex.map(one, items), 1):
            res.append(r)
            if i % 10 == 0:
                bad = sum(1 for x in res if not x["ok"])
                print("  %d/%d 失败 %d，用时 %.0fs" % (i, len(items), bad, time.time() - t0), flush=True)

    good = [r["item"] for r in res if r["ok"]]
    bad = [r for r in res if not r["ok"]]
    (ROOT / args.out).write_text(json.dumps(good, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("通过 %d / %d" % (len(good), len(res)), flush=True)
    for r in bad:
        print("  ✗ %s %s" % (r["id"], r["reason"]), flush=True)
    import collections
    print("intent:", dict(collections.Counter(i["intent"] for i in good)), flush=True)
    print("attr  :", dict(collections.Counter(i["attr"] for i in good)), flush=True)
    print("action:", dict(collections.Counter(i["action"] for i in good)), flush=True)


if __name__ == "__main__":
    main()
