# -*- coding: utf-8 -*-
"""把新标注的真实语料条目并入 data/eval_set_real.json。

并入策略
--------
1) **全部进 holdout**：这些条目是今天新抓、新标的，没有参与任何规则/词表/Prompt 的
   调参，因此对"泛化能力"这个结论而言它们是合法的留出样本。原真实集 holdout 只有
   15 条（1 条 = 6.7pp），并入后 holdout 显著变厚，区间收窄。
2) **选取按意图轮转，优先非生鲜**：真实集原本 64.7% 是 product_quality（品类偏斜），
   选取时优先补其它意图与其它品类，避免新条目继续压在一个意图上。
3) 合并前做不变量自校验：intent 合法、attr→action 合策略矩阵、ANSWER 的 must 必须
   是条款原文词、ESCALATE/CLARIFY 的 must 必须是字段词、id 不与已有条目冲突。
   任一不过 → 非零退出、不写盘。

用法：
  python scripts/add_real_items.py --in data/eval_set_real_new_labeled.json --take 40 [--dry-run]
"""
import argparse
import json
import pathlib
import shutil
import sys
from collections import Counter, defaultdict

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
KB = json.loads((ROOT / "data" / "knowledge.json").read_text(encoding="utf-8"))
ALL_CONTENT = "\n".join(e["content"] for e in KB["entries"])
VALID_INTENTS = [i["id"] for i in KB["intents"]] + ["OUT_OF_SCOPE"]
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

# 选取材质优先级：先补非生鲜（修品类偏斜），生鲜只在其余类别取够后补
CAT_PRIO = ["数码", "服饰美妆", "家电", "日百", "宠物", "其他", "生鲜食品"]


def check(it):
    errs = []
    if it["intent"] not in VALID_INTENTS:
        errs.append("intent 非法：%s" % it["intent"])
    if it["attr"] not in ACTION_BY_ATTR:
        errs.append("attr 非法")
    elif ACTION_BY_ATTR[it["attr"]] != it["action"]:
        errs.append("action 与归因不符（%s/%s）" % (it["attr"], it["action"]))
    must = it.get("must") or []
    if not (1 <= len(must) <= 3):
        errs.append("must 词数应为 1~3")
    if it["action"] == "ANSWER":
        bad = [w for w in must if w not in ALL_CONTENT]
        if bad:
            errs.append("ANSWER 的 must 不是条款原文词：%s" % bad)
        if it["hard"] is not False:
            errs.append("ANSWER 的 hard 必须为 false")
    elif it["action"] == "ESCALATE":
        bad = [w for w in must if w not in FIELD_WORDS]
        if bad:
            errs.append("ESCALATE 的 must 不是工单字段词：%s" % bad)
        if it["hard"] is not True:
            errs.append("ESCALATE 的 hard 必须为 true")
    else:
        bad = [w for w in must if w not in CLARIFY_WORDS]
        if bad:
            errs.append("CLARIFY 的 must 不是可追问参数：%s" % bad)
        if it["hard"] is not True:
            errs.append("CLARIFY 的 hard 必须为 true")
    if not (it.get("note") or "").strip():
        errs.append("note 为空")
    if not (it.get("q") or "").strip():
        errs.append("q 为空")
    return errs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default="data/eval_set_real_new_labeled.json")
    ap.add_argument("--take", type=int, default=40)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    labeled = json.loads((ROOT / args.inp).read_text(encoding="utf-8"))
    evp = ROOT / "data" / "eval_set_real.json"
    d = json.loads(evp.read_text(encoding="utf-8"))
    old = d["items"]
    old_ids = {it["id"] for it in old}
    old_intents = Counter(it["intent"] for it in old)

    # ① 逐条机械校验
    ok_rows, rejected = [], []
    for g in labeled:
        if g["id"] in old_ids:
            rejected.append((g["id"], "id 与已有条目冲突"))
            continue
        it = {
            "id": g["id"], "q": g["_source_text"].strip(),
            "intent": g["intent"], "attr": g["attr"], "action": g["action"],
            "must": g["must"], "hard": g["hard"],
            "note": (g.get("note") or "").strip(),
            "split": "holdout",
        }
        errs = check(it)
        if errs:
            rejected.append((g["id"], "；".join(errs)))
            continue
        it["_category"] = g.get("_category", "")
        it["_merchant"] = g.get("_source_url", "")
        ok_rows.append(it)
    print("标注通过 %d 条，校验不过 %d 条" % (len(ok_rows), len(rejected)))
    for i, r in rejected:
        print("   ✗ %s %s" % (i, r))

    # ② 选取：意图轮转 + 品类优先
    by_intent = defaultdict(list)
    for it in ok_rows:
        by_intent[it["intent"]].append(it)
    for v in by_intent.values():
        v.sort(key=lambda x: (CAT_PRIO.index(x["_category"]) if x["_category"] in CAT_PRIO else 99, x["id"]))

    # 意图顺序：先用现有真实集没覆盖到的意图，再按知识库意图表顺序
    intent_order = [i["id"] for i in KB["intents"]]
    idx = {iid: n for n, iid in enumerate(intent_order)}
    intent_order.sort(key=lambda iid: (old_intents.get(iid, 0) > 0, idx[iid]))

    chosen, round_no = [], 0
    while len(chosen) < args.take:
        progressed = False
        for iid in intent_order:
            pool = by_intent.get(iid) or []
            if round_no < len(pool):
                chosen.append(pool[round_no])
                progressed = True
                if len(chosen) >= args.take:
                    break
        if not progressed:
            break
        round_no += 1

    print("\n选取 %d 条：意图分布 %s" % (len(chosen), dict(Counter(c["intent"] for c in chosen))))
    print("品类分布：%s" % dict(Counter(c["_category"] for c in chosen)))
    print("动作分布：%s" % dict(Counter(c["action"] for c in chosen)))

    if args.dry_run:
        print("\n--dry-run，未写盘。预览前 8 条：")
        for c in chosen[:8]:
            print("  %s | %s | %s/%s/%s | must=%s | %s" % (
                c["id"], c["q"][:40], c["intent"], c["attr"], c["action"], c["must"], c["note"][:40]))
        return

    # ③ 写盘（先备份）
    bak = evp.with_suffix(".json.bak_20261130")
    shutil.copy2(evp, bak)
    for c in chosen:
        c.pop("_category", None)
        c.pop("_merchant", None)
    d["items"] = old + chosen
    d.setdefault("meta", {})["holdout_expansion"] = {
        "date": "2026-11-30",
        "added": [c["id"] for c in chosen],
        "source": "黑猫投诉 /sitemap/ 全量池补抓（scripts/crawl_blackcat.py），"
                  "经 scripts/select_real_candidates.py 过滤、scripts/label_real_items.py 标注",
        "split": "全部进 holdout（未参与任何规则/词表/Prompt 调参）",
        "note": "金标准由 DeepSeek 标注 + 本人机械校验修正，与原 68 条同口径；"
                "可信度仍低于本人标注的合成集",
    }
    evp.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    dev = sum(1 for it in d["items"] if it["split"] == "dev")
    ho = sum(1 for it in d["items"] if it["split"] == "holdout")
    print("\n已写入 %s" % evp.name)
    print("新分布：共 %d 条 = dev %d / holdout %d" % (len(d["items"]), dev, ho))
    print("意图覆盖：%d / %d" % (len(set(it["intent"] for it in d["items"])), len(VALID_INTENTS)))
    print("attr：", dict(Counter(it["attr"] for it in d["items"])))
    print("action：", dict(Counter(it["action"] for it in d["items"])))
    print("备份：", bak.name)


if __name__ == "__main__":
    main()
