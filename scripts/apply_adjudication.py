# -*- coding: utf-8 -*-
"""把「双模型独立标注 + 本人仲裁」的结论应用到真实语料评测集。

背景
----
真实语料集的金标准由 AI 标注，而**标注方与被测模型是同一个模型家族**——这是必须写明的
循环性风险。缓解办法：同一批语料用两个不同模型各标一遍（deepseek-flash / deepseek-v4-pro），
再由本人对不一致的条目逐条仲裁。

本脚本做两件事：
  1) 把仲裁结论写回 `data/eval_set_real_new_labeled.json` → `data/eval_set_real_new_labeled_adjudicated.json`
  2) 把仲裁后的标签写回 `data/eval_set_real.json` 里对应的新条目（只改这 40 条新条目，
     不动原有 68 条），并在 note 里留痕

仲裁记录在 `data/label_adjudication.json`（含每条的判定理由）。

用法：python scripts/apply_adjudication.py [--dry-run]
"""
import argparse
import json
import pathlib
import shutil
import sys

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
KB = json.loads((ROOT / "data" / "knowledge.json").read_text(encoding="utf-8"))
ALL_CONTENT = "\n".join(e["content"] for e in KB["entries"])
ACTION_BY_ATTR = {
    "NORMAL": "ANSWER", "PRODUCT_UX": "ANSWER", "USER_VAGUE": "CLARIFY",
    "MODEL_BOUNDARY": "ESCALATE", "KNOWLEDGE_GAP": "ESCALATE", "ENGINEERING_BUG": "ESCALATE",
}
FIELD_WORDS = {
    "人工", "订单号", "商品ID", "会员ID", "报错码", "支付流水号", "手机号", "手机型号",
    "微信/小程序版本", "商品链接", "拼团订单号", "是否就医", "收货地址", "门店",
    "投诉事项", "用户原始问题", "批次", "有效期", "状态", "核销",
}
CLARIFY_WORDS = {"订单号", "收货地址", "投诉事项", "商品ID", "门店"}


def check(it):
    errs = []
    if ACTION_BY_ATTR.get(it["attr"]) != it["action"]:
        errs.append("action 与归因不符")
    if it["action"] == "ANSWER":
        bad = [w for w in it["must"] if w not in ALL_CONTENT]
        if bad:
            errs.append("ANSWER 的 must 不是条款原文词：%s" % bad)
        if it["hard"] is not False:
            errs.append("ANSWER 的 hard 必须 false")
    elif it["action"] == "ESCALATE":
        bad = [w for w in it["must"] if w not in FIELD_WORDS]
        if bad:
            errs.append("ESCALATE 的 must 不是工单字段词：%s" % bad)
        if it["hard"] is not True:
            errs.append("ESCALATE 的 hard 必须 true")
    else:
        bad = [w for w in it["must"] if w not in CLARIFY_WORDS]
        if bad:
            errs.append("CLARIFY 的 must 不是可追问参数：%s" % bad)
        if it["hard"] is not True:
            errs.append("CLARIFY 的 hard 必须 true")
    return errs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    adj = json.loads((ROOT / "data" / "label_adjudication.json").read_text(encoding="utf-8"))
    dec = {d["id"]: d for d in adj["decisions"]}

    labp = ROOT / "data" / "eval_set_real_new_labeled.json"
    labeled = json.loads(labp.read_text(encoding="utf-8"))

    # ① 写回标注源文件
    n_lab = 0
    for g in labeled:
        d = dec.get(g["id"])
        if not d:
            continue
        g["intent"] = d["intent"]
        g["attr"] = d["attr"]
        g["action"] = d["action"]
        g["must"] = d["must"]
        g["hard"] = d.get("hard", d["action"] != "ANSWER")
        g["note"] = "%s（双标仲裁，取%s）" % (g.get("note", "").rstrip("；。"), d["take"])
        errs = check(g)
        if errs:
            print("✗ %s 仲裁后自校验不过：%s" % (g["id"], "；".join(errs)))
            sys.exit(1)
        n_lab += 1
    out_lab = ROOT / "data" / "eval_set_real_new_labeled_adjudicated.json"
    out_lab.write_text(json.dumps(labeled, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("标注源文件已更新 %d 条 → %s" % (n_lab, out_lab.name))

    # ② 写回真实集
    evp = ROOT / "data" / "eval_set_real.json"
    d = json.loads(evp.read_text(encoding="utf-8"))
    by_id = {g["id"]: g for g in labeled}
    changed = 0
    for it in d["items"]:
        g = by_id.get(it["id"])
        if not g:
            continue
        new = (it["intent"], it["attr"], it["action"], tuple(it["must"]), it["hard"])
        old = (g and it["intent"], it["attr"], it["action"], tuple(it["must"]), it["hard"])
        cur = (it["intent"], it["attr"], it["action"], tuple(it["must"]), it["hard"])
        newv = (g["intent"], g["attr"], g["action"], tuple(g["must"]), g["hard"])
        if cur != newv:
            changed += 1
        it["intent"] = g["intent"]
        it["attr"] = g["attr"]
        it["action"] = g["action"]
        it["must"] = g["must"]
        it["hard"] = g["hard"]
        it["note"] = g["note"]
        errs = check(it)
        if errs:
            print("✗ %s 写回后自校验不过：%s" % (it["id"], "；".join(errs)))
            sys.exit(1)

    if args.dry_run:
        print("--dry-run，未写盘（将更新 %d 条）" % changed)
        return
    bak = evp.with_suffix(".json.bak_adjudication_20261130")
    shutil.copy2(evp, bak)
    d.setdefault("meta", {})["label_adjudication"] = {
        "date": "2026-11-30",
        "method": "同一批语料用 deepseek-flash 与 deepseek-v4-pro 各独立标一遍，"
                  "对不一致的 18 条由本人按项目口径逐条仲裁并记录理由。",
        "agreement": {"intent": "69/84 = 82.1%", "attr": "63/84 = 75.0%",
                      "action": "79/84 = 94.0%", "all3": "50/84 = 59.5%",
                      "must_identical": "43/84 = 51.2%", "must_overlap": "81.0%"},
        "adjudicated": sorted(dec.keys()),
        "file": "data/label_adjudication.json",
        "script": "scripts/apply_adjudication.py",
    }
    evp.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("真实集已更新 %d 条，备份：%s" % (changed, bak.name))


if __name__ == "__main__":
    main()
