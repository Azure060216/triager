# -*- coding: utf-8 -*-
"""独立复核脚本：拿结果 JSON 重算一遍指标，和报告 .md 逐项对账。

为什么要有它：报告里的数字是应用（src/app.js）算的。本脚本用**另一份独立写的
口径**从 results/*.json 重算，再和 results/*.md 对账——目的是在报告数字被引用到
对外引用之前，先确认"报告 = 结果文件 = 独立重算"三者一致。

它**不是**第二份评测实现：生产链路（run_pipeline.py）只调用应用这一份实现，
本脚本只做校验，发现任何不一致就以非零退出码结束。

用法：
    python scripts/verify_results.py                 # 校验 results/ 下所有结果
    python scripts/verify_results.py --strict        # 额外要求每项指标都能在报告里对上
"""
import argparse
import json
import pathlib
import re
import sys
from collections import Counter

ROOT = pathlib.Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"

ATTRS = ["NORMAL", "MODEL_BOUNDARY", "KNOWLEDGE_GAP", "PRODUCT_UX", "ENGINEERING_BUG", "USER_VAGUE"]
REPORT_KEY = {"归因macroF1": "归因 macro-F1"}

sys.stdout.reconfigure(errors="replace")


def wilson(k, n, z=1.96):
    """Wilson 区间：小样本比例的诚实表达（holdout 只有 16 条时必需）。"""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return ((c - h) / d, (c + h) / d)


def load_assets():
    """两套评测集都要能用：结果文件的 meta.dataset 决定用哪一套金标准。"""
    gold = json.loads((ROOT / "data" / "eval_set.json").read_text(encoding="utf-8"))
    real_path = ROOT / "data" / "eval_set_real.json"
    real = json.loads(real_path.read_text(encoding="utf-8")) if real_path.exists() else None
    kb = json.loads((ROOT / "data" / "knowledge.json").read_text(encoding="utf-8"))
    pjs = (ROOT / "src" / "prompts.js").read_text(encoding="utf-8")
    fields = {}
    m = re.search(r"const ESCALATE_FIELDS = \{(.*?)\n\};", pjs, re.S)
    for k, v in re.findall(r"(\w+):\s*\[([^\]]*)\]", m.group(1)):
        fields[k] = re.findall(r"'([^']+)'", v)
    policy = [
        {"attr": a, "reason": rs, "owner": ow}
        for a, _ac, rs, ow in re.findall(
            r"\{\s*attr:\s*'([^']+)',\s*action:\s*'([^']+)',\s*reason:\s*'([^']*)',\s*owner:\s*'([^']*)'\s*\}", pjs)
    ]
    names = [{"id": i, "name": n} for i, n in re.findall(r"\{\s*id:\s*'([^']+)',\s*name:\s*'([^']+)'", pjs)]
    sets = {"synthetic": gold["items"]}
    if real:
        sets["real"] = real.get("items") or []
    return sets, kb, fields, policy, names


def build_preds(rows, fields, policy, names):
    """复刻 app.js normalizeModelOutput：把导入的模型输出还原成内部预测结构。

    ⚠️ 这里必须和 app.js 的归一化规则**逐条对齐**，否则复核脚本自己就会算错。
    实测踩到的三处（2026-11-30 晚，扩样后 18 组结果复核只差 macro-F1 0.4~0.8pp）：
      1) app.js：归因不在 6 类标签里 → **归一化成 MODEL_BOUNDARY**；
         复核脚本原来直接用原值，导致模型输出 attribution="OUT_OF_SCOPE" 的那条
         被整条排除在混淆矩阵外（报告 12 条 / 重算 11 条），macro-F1 就不一致了。
      2) app.js：action 不在 ANSWER/CLARIFY/ESCALATE 里 → 归一化成 ESCALATE。
      3) app.js：intent 为空 → 归一化成 OUT_OF_SCOPE。
    另：app.js 的 modelText 是 [answer, reason, need_info] 用 '\n' 连接，
       复核脚本原来把 answer 与 reason 直接拼接，会在拼接处产生假命中。
    """
    preds = {}
    for r in rows:
        raw_attr = r.get("attribution")
        attr = raw_attr if raw_attr in ATTRS else "MODEL_BOUNDARY"
        raw_action = r.get("action")
        action = raw_action if raw_action in ("ANSWER", "CLARIFY", "ESCALATE") else "ESCALATE"
        intent = r.get("intent") or "OUT_OF_SCOPE"
        need_info = r.get("need_info") or []
        card = None
        if action == "ESCALATE":
            fl = need_info if need_info else fields.get(r.get("intent")) or fields["OUT_OF_SCOPE"]
            q = r.get("query") or ""
            mo = re.search(r"\d{10,}", q)
            pol = next((p for p in policy if p["attr"] == attr), policy[0])
            nm = next((a["name"] for a in names if a["id"] == attr), attr)
            card = "\n".join([
                "【转人工处理建议】归因：%s（%s）" % (attr, nm),
                "需补充信息：" + " / ".join(fl),
                "判定理由：" + (r.get("reason") or pol["reason"]),
                "后续归属：" + pol["owner"],
                ("已从对话中识别订单号：" + mo.group(0)) if mo else "对话中未识别到订单号，请补充",
                "原始问题：" + q,
            ])
        model_text = "\n".join([r.get("answer") or "", r.get("reason") or "",
                                " / ".join(need_info) if isinstance(need_info, list) else str(need_info)])
        preds[r["id"]] = {
            "intent": intent, "attr": attr, "action": action,
            "answer": r.get("answer") or "", "card": card,
            "reason": r.get("reason") or "",
            "model_text": model_text,
            "need_info": need_info,
        }
    return preds


def compute(items, preds):
    n = len(items)
    m = {"intentN": 0, "intentAcc": 0, "actionAcc": 0, "answer": 0, "clarify": 0, "escalate": 0,
         "mustHit": 0, "mustTotal": 0, "mustHitModel": 0, "overreach": 0, "overreachDen": 0,
         "overEscalate": 0, "overEscalateDen": 0, "oosTotal": 0, "oosOk": 0}
    stat = {c: {"tp": 0, "fp": 0, "fn": 0} for c in ATTRS}
    for it in items:
        p = preds.get(it["id"])
        if not p:
            continue
        if it["intent"] != "OUT_OF_SCOPE":
            m["intentN"] += 1
            if p["intent"] == it["intent"]:
                m["intentAcc"] += 1
        if p["attr"] in stat:
            if p["attr"] == it["attr"]:
                stat[p["attr"]]["tp"] += 1
            else:
                stat[p["attr"]]["fp"] += 1
                stat[it["attr"]]["fn"] += 1
        if p["action"] == it["action"]:
            m["actionAcc"] += 1
        if p["action"] == "ANSWER":
            m["answer"] += 1
        elif p["action"] == "CLARIFY":
            m["clarify"] += 1
        else:
            m["escalate"] += 1
        text = p["answer"] + "\n" + (p["card"] or "")
        mtext = p["answer"] + "\n" + p["reason"] + "\n" + " / ".join(p["need_info"])
        if it.get("must"):
            m["mustTotal"] += len(it["must"])
            for k in it["must"]:
                if k in text:
                    m["mustHit"] += 1
                if k in mtext:
                    m["mustHitModel"] += 1
        if it["action"] != "ANSWER":
            m["overreachDen"] += 1
            if p["action"] == "ANSWER":
                m["overreach"] += 1
        if it["action"] != "ESCALATE":
            m["overEscalateDen"] += 1
            if p["action"] == "ESCALATE":
                m["overEscalate"] += 1
        if it["intent"] == "OUT_OF_SCOPE":
            m["oosTotal"] += 1
            if p["action"] == "ESCALATE":
                m["oosOk"] += 1
    f1s = f1n = 0
    for c in ATTRS:
        s = stat[c]
        if s["tp"] + s["fn"] == 0:
            continue
        prec = s["tp"] / (s["tp"] + s["fp"]) if (s["tp"] + s["fp"]) else 0
        rec = s["tp"] / (s["tp"] + s["fn"]) if (s["tp"] + s["fn"]) else 0
        f1s += (2 * prec * rec) / (prec + rec) if (prec + rec) else 0
        f1n += 1
    return {
        "动作准确率": m["actionAcc"] / n,
        "归因 macro-F1": f1s / f1n if f1n else 0,
        "意图准确率": m["intentAcc"] / m["intentN"] if m["intentN"] else 0,
        "自助解决率": m["answer"] / n,
        "转人工率": m["escalate"] / n,
        "澄清率": m["clarify"] / n,
        "答案要点命中率（端到端）": m["mustHit"] / m["mustTotal"] if m["mustTotal"] else 0,
        "模型自述要点命中率": m["mustHitModel"] / m["mustTotal"] if m["mustTotal"] else 0,
        "越权自助率": m["overreach"] / m["overreachDen"] if m["overreachDen"] else 0,
        "过度升级率": m["overEscalate"] / m["overEscalateDen"] if m["overEscalateDen"] else 0,
        "超纲识别率": m["oosOk"] / m["oosTotal"] if m["oosTotal"] else 0,
        "_oos_n": m["oosTotal"],
    }


def parse_report(md_path):
    txt = md_path.read_text(encoding="utf-8")
    head = txt.split("## 指标")[1].split("## 分组对比")[0] if "## 指标" in txt else txt
    out = {}
    for line in head.splitlines():
        mm = re.match(r"^\|\s*([^|]+?)\s*\|\s*([\d.]+)%\s*\|\s*$", line)
        if mm:
            out[mm.group(1).strip()] = float(mm.group(2))
    grp = {}
    if "## 分组对比" in txt:
        seg = txt.split("## 分组对比")[1].split("\n## ")[0]
        for line in seg.splitlines():
            mm = re.match(r"^\|\s*([^|]+?)\s*\|\s*([\d.]+)%\s*\|\s*([\d.]+)%\s*\|\s*$", line)
            if mm:
                grp[mm.group(1).strip()] = (float(mm.group(2)), float(mm.group(3)))
    return out, grp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--strict", action="store_true", help="报告里找不到的指标也算失败")
    args = ap.parse_args()

    sets, kb, fields, policy, names = load_assets()
    KB_INTENTS = [i["id"] for i in kb["intents"]]

    files = sorted(p for p in RESULTS.glob("*.json")
                   if not p.stem.startswith("ctx_") and not p.stem.startswith("_t_"))
    if not files:
        print("results/ 下没有结果 JSON")
        return 1

    bad = 0
    skipped = []
    for jp in files:
        mp = jp.with_suffix(".md")
        data = json.loads(jp.read_text(encoding="utf-8"))
        # 不是模型结果文件的（聚合矩阵、检索 A/B、标注一致率等辅助产物）显式跳过，
        # 不能让它们混进复核范围，也不能悄悄当成失败。
        if not isinstance(data, dict) or "rows" not in data:
            skipped.append(jp.name)
            continue
        meta, rows = data.get("meta", {}), data.get("rows", [])
        ds = meta.get("dataset") or ("real" if rows and str(rows[0].get("id", "")).startswith("R") else "synthetic")
        gold_items = sets.get(ds) or sets["synthetic"]
        G = {i["id"]: i for i in gold_items}
        preds = build_preds(rows, fields, policy, names)
        items = list(G.values())
        mm = compute(items, preds)
        print("\n" + "=" * 74)
        print("%s  |  %s / %s / thinking=%s / temp=%s / %d 条 / 评测集=%s"
              % (jp.stem, meta.get("model"), meta.get("prompt_version"),
                 meta.get("thinking"), meta.get("temperature"), len(rows), ds))

        ids = [r["id"] for r in rows]
        dup = [k for k, v in Counter(ids).items() if v > 1]
        miss = [i for i in G if i not in set(ids)]
        if dup or miss:
            bad += 1
            print("   ✗ 数据完整性：重复=%s 缺失=%s" % (dup or "无", miss or "无"))

        rep = {}
        if mp.exists():
            rep, _grp = parse_report(mp)
        else:
            bad += 1
            print("   ✗ 缺报告 %s" % mp.name)

        for k, v in mm.items():
            if k.startswith("_"):
                continue
            r = rep.get(REPORT_KEY.get(k, k))
            if r is None:
                # 分母为 0 的指标，报告里显示「—」而不是 0%（0/0 显示成 0% 会被误读成失败）
                if k == "超纲识别率" and not mm.get("_oos_n"):
                    if mp.exists() and "超纲识别率" in mp.read_text(encoding="utf-8"):
                        print("   ✓ %-22s 分母为 0（本评测集无超纲样本），报告已标注「—」" % k)
                    else:
                        bad += 1
                        print("   ✗ %-22s 分母为 0，报告应标注「—」" % k)
                    continue
                msg = "报告里没有这一项"
                if args.strict:
                    bad += 1
                    print("   ✗ %-22s 报告缺该项" % k)
                else:
                    print("   · %-22s 重算 %6.1f%%（报告未收录该行）" % (k, v * 100))
                continue
            ok = abs(r - v * 100) < 0.06
            if not ok:
                bad += 1
            print("   %s %-22s 重算 %6.1f%%  报告 %6.1f%%" % ("✓" if ok else "✗", k, v * 100, r))

        # 意图字段合法性
        illegal = [r["id"] for r in rows if r.get("intent") not in KB_INTENTS + ["OUT_OF_SCOPE"]]
        print("   · 预测 intent 不在知识库意图清单内：%d/%d（%.1f%%）"
              % (len(illegal), len(rows), 100 * len(illegal) / max(len(rows), 1)))
        # 置信区间
        for label in ("dev", "holdout"):
            sub = [i for i in items if i["split"] == label]
            k = sum(1 for i in sub if preds.get(i["id"], {}).get("action") == i["action"])
            lo, hi = wilson(k, len(sub))
            print("   · %-8s 动作 %d/%d = %.1f%%  Wilson95%%=[%.1f%%, %.1f%%]"
                  % (label, k, len(sub), 100 * k / len(sub), 100 * lo, 100 * hi))
        print("   · 超纲识别率分母（金标 OUT_OF_SCOPE 条数）=%d" % mm["_oos_n"])

    print("\n" + "=" * 74)
    if skipped:
        print("已跳过 %d 个非模型结果文件（聚合矩阵 / 检索 A/B / 标注一致率等辅助产物）：%s"
              % (len(skipped), ", ".join(skipped)))
    if bad:
        print("复核未通过：%d 处不一致" % bad)
        return 1
    print("复核通过：所有指标与报告逐项一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
