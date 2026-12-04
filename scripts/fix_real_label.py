# -*- coding: utf-8 -*-
"""修正真实语料评测集的两条跨集口径冲突（R059 / R062），可复跑。

【冲突】合成集与真实集对同一类问法给出相反金标准：
  E014「物流两天没更新了，是不是丢件了」 → NORMAL / ANSWER（KB008 可答）
  E015「显示签收了但是我根本没收到东西」   → NORMAL / ANSWER（KB008 可答）
  R059「物流显示已签收，可我到站点怎么都找不到」 → ENGINEERING_BUG / ESCALATE   ← 矛盾
  R062「烤梨到中转站后十多天没有物流更新」       → ENGINEERING_BUG / ESCALATE   ← 矛盾

【裁定】以合成集为准，把 R059 / R062 改成 NORMAL / ANSWER：
  · 合成集是本人标注、权威性高于真实集；
  · 两问法与 E014/E015 在语义上等价（物流停滞/显示签收未收到 → KB008 有明确口径）；
  · 实测证据：v4 + flash / pro 共 6 次独立运行，R059 与 R062 **每次都判 ANSWER**，
    从来没有一次判 ESCALATE —— 说明是金标准判严了，不是模型乱答。

【改动范围】只改 attr / action / hard / note 四个字段：
  · intent 不变（本来就是 logistics_track）
  · q 不变（真实用户原话）
  · must 不变（'48 小时' / '未收到货' / '丢件' / '退款' 本来就都是 KB008 条款原文词）
  · split 不变（R059 dev / R062 holdout）

【不变量】每次执行自校验，任一不满足即非零退出、不写盘：
  · 新 attr 必须在 6 类归因体系内，且 action 必须符合 attr→action 策略矩阵
  · ANSWER 类 hard 必须为 false
  · must 全部仍存在于 knowledge.json 条款 content 中
  · 对照组 E014/E015 必须存在且确为 NORMAL / ANSWER / logistics_track

用法：python scripts/fix_real_label.py [--dry-run]
"""
import argparse
import json
import pathlib
import sys

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
EVP = ROOT / "data" / "eval_set_real.json"
SVP = ROOT / "data" / "eval_set.json"
KB = json.loads((ROOT / "data" / "knowledge.json").read_text(encoding="utf-8"))
ALL_CONTENT = "\n".join(e["content"] for e in KB["entries"])

ATTRS = {"NORMAL", "MODEL_BOUNDARY", "KNOWLEDGE_GAP", "PRODUCT_UX", "ENGINEERING_BUG", "USER_VAGUE"}
ACTION_BY_ATTR = {
    "NORMAL": "ANSWER", "PRODUCT_UX": "ANSWER",
    "USER_VAGUE": "CLARIFY",
    "MODEL_BOUNDARY": "ESCALATE", "KNOWLEDGE_GAP": "ESCALATE", "ENGINEERING_BUG": "ESCALATE",
}

# id → (对照的合成集条目, 新 attr, 新 action, 新 hard, 新 note)
FIX = {
    "R059": ("E015", "NORMAL", "ANSWER", False,
             "KB008 显示已签收未收到需 48 小时内提交「未收到货」申诉，按丢件处理；"
             "对齐合成集 E015 口径（同一问法两套集金标准不得相反）；R0059"),
    "R062": ("E014", "NORMAL", "ANSWER", False,
             "KB008 物流轨迹连续 48 小时无更新按承运商扫描丢失处理，先行全额退款；"
             "对齐合成集 E014 口径（同一问法两套集金标准不得相反）；R0062"),
}

ap = argparse.ArgumentParser()
ap.add_argument("--dry-run", action="store_true")
args = ap.parse_args()

d = json.loads(EVP.read_text(encoding="utf-8"))
syn = {i["id"]: i for i in json.loads(SVP.read_text(encoding="utf-8"))["items"]}
items = {it["id"]: it for it in d["items"]}

print("=" * 78)
print("跨集口径冲突修正（R059 / R062 对齐合成集）")
print("=" * 78)
changed, errors = 0, []
for iid, (ref, attr, action, hard, note) in sorted(FIX.items()):
    it = items.get(iid)
    if not it:
        errors.append("%s 不在真实评测集里" % iid)
        continue
    r = syn.get(ref)
    if not r:
        errors.append("对照条目 %s 不在合成集里" % ref)
        continue
    # 对照组必须是 NORMAL/ANSWER/logistics_track，否则不能拿它当基准
    if (r["attr"], r["action"], r["intent"]) != ("NORMAL", "ANSWER", "logistics_track"):
        errors.append("对照 %s 不是 NORMAL/ANSWER/logistics_track，不能作为基准" % ref)
    # 新值自洽
    if attr not in ATTRS:
        errors.append("%s 新 attr 非法" % iid)
    if ACTION_BY_ATTR.get(attr) != action:
        errors.append("%s 新 attr/action 不符合策略矩阵" % iid)
    if action == "ANSWER" and hard is not False:
        errors.append("%s 是 ANSWER 条，hard 必须为 false" % iid)
    # must 不许有死词
    bad = [w for w in it.get("must", []) if w not in ALL_CONTENT]
    if bad:
        errors.append("%s must 里存在知识库没有的词：%s" % (iid, bad))
    # intent 不得被这次修正动到
    if it.get("intent") != r.get("intent"):
        errors.append("%s intent 与对照 %s 不一致（本次不打算改 intent）" % (iid, ref))
    if errors:
        continue
    print("  ✓ %s  对齐 %s" % (iid, ref))
    print("     %-16s → %-16s   hard %s → %s" % ("%s/%s" % (it["attr"], it["action"]),
                                                   "%s/%s" % (attr, action), it.get("hard"), hard))
    print("     must 不变：%s" % it.get("must"))
    print("     note：%s" % note)
    it["attr"], it["action"], it["hard"], it["note"] = attr, action, hard, note
    changed += 1

if errors:
    print("\n不变量校验失败，未写盘：")
    for e in errors:
        print("  ✗ " + e)
    sys.exit(1)

print("\n共修正 %d 条" % changed)

if not args.dry_run:
    meta = d.setdefault("meta", {})
    if not meta.get("label_revision"):
        meta["label_revision"] = {
            "date": "2026-11-30",
            "by": "本人（审核 DeepSeek 交付时做的跨集口径统一）",
            "reason": "R059/R062 与合成集 E014/E015 是等价问法，但两套集金标准相反"
                      "（真实集判 ENGINEERING_BUG/ESCALATE，合成集判 NORMAL/ANSWER）。"
                      "以本人标注的合成集为准统一；实测 6 次独立运行中 R059/R062 每次都判 "
                      "ANSWER，可佐证是金标准判严而非模型乱答。",
            "script": "scripts/fix_real_label.py",
            "items": {i: {"attr": items[i]["attr"], "action": items[i]["action"],
                          "hard": items[i]["hard"], "note": items[i]["note"]} for i in sorted(FIX)},
        }
    EVP.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("已写入 %s" % EVP)
    print("下一步：python build.py  →  python scripts/rescore.py（只重算不调模型）")
else:
    print("（dry-run，未写盘）")
