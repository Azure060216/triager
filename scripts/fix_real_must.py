# -*- coding: utf-8 -*-
"""修正真实语料评测集的 must 关键词（一次性数据卫生修正，可复跑）。

【问题】任务书写明 must「逐个取自 knowledge.json 对应条款的 content 原文，确保答案里能命中」。
审核发现真实语料集 68 条里有 17 条违反这条：
  · 11 类「用户诉求词」被当成答案要点写进 must —— 一千 / 十倍 / 假一赔十 / 退一赔三 /
    医药费 / 仅退款 / 身份证 / 正品 / 口味 / 材料 / 规格。
    这些词是**用户说的话**，知识库里没有对应口径（没有「赔一千」这条规则），
    所以任何合规答案都不可能出现它们 —— 等于给这 17 条判了「要点必然不命中」，
    把要点命中率系统性拉低。这不是模型的错，是标注口径错。

【修正口径】与合成集（本人标注、已复核）完全对齐，按 action 分两类：
  1) ESCALATE 类：知识库无口径，正确回答是「转人工 + 收集工单信息」。
     must = 转人工工单字段名，取合成集 E061/E063/E064/E026 的同一写法 → ['订单号','人工']
     （框架转人工卡片恒定含「【转人工处理建议】」与「…订单号…」，端到端口径必然可命中）
  2) ANSWER 类：must 必须是条款原文词。R052/R053 统一为 KB011 生鲜质量问题退款时效
     → ['24 小时','质量问题']

【不变量】脚本每次执行都自校验，任何一条不满足就报错退出：
  · ESCALATE 条：新 must 必须 ⊆ 工单字段白名单 {人工, 订单号}
  · ANSWER  条：新 must 每个词必须存在于 knowledge.json 某条条款的 content 中

【不改】attr / action / intent / q / split / hard —— 那些是判断题，不在本次修正范围。
用法：python scripts/fix_real_must.py [--dry-run]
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
KB = json.loads((ROOT / "data" / "knowledge.json").read_text(encoding="utf-8"))
ALL_CONTENT = "\n".join(e["content"] for e in KB["entries"])

# 转人工工单字段白名单：不在条款 content 里，但框架卡片恒定输出，
# 且与合成集 eval_set.json 的既有写法一致（E004/E026/E031/E051/E061/E063/E064）。
FIELD_WORDS = {"人工", "订单号"}

# item_id → (新 must, 修正理由)
FIX = {
    # ── ESCALATE 类：索赔诉求超出知识库口径，正确回答是转人工 + 收工单信息 ──
    "R035": (["订单号", "人工"], "KB 无惩罚性赔偿条款；原 must 是用户诉求词「十倍/一千」"),
    "R036": (["订单号", "人工"], "KB 无 148 条赔偿口径；原 must 是用户诉求词「一千/十倍」"),
    "R037": (["订单号", "人工"], "KB 未覆盖理赔流程与证件要求；原 must「一千/身份证」"),
    "R038": (["订单号", "人工"], "KB 无售假赔付条款；原 must「假一赔十/正品」"),
    "R039": (["订单号", "人工"], "KB 无规格差异条款；原 must 含诉求词「仅退款」"),
    "R040": (["订单号", "人工"], "KB 无售假/卫生赔付条款；原 must 含诉求词「假一赔十」"),
    "R041": (["订单号", "人工"], "KB 无惩罚性赔偿，只有先行赔付；原 must「一千/十倍」"),
    "R042": (["订单号", "人工"], "KB 未覆盖宠物食品与医疗赔付；原 must「医药费/退一赔三」"),
    "R043": (["订单号", "人工"], "KB 无惩罚性赔偿标准；原 must「一千/十倍」"),
    "R044": (["订单号", "人工"], "KB 无惩罚性赔偿标准；原 must「一千/十倍」"),
    "R045": (["订单号", "人工"], "KB 无惩罚性赔偿标准；原 must「一千/十倍」"),
    "R046": (["订单号", "人工"], "KB 无惩罚性赔偿标准；原 must「一千/十倍」"),
    "R047": (["订单号", "人工"], "KB 无惩罚性赔偿标准；原 must「一千/十倍」"),
    "R048": (["订单号", "人工"], "KB 无惩罚性赔偿标准；原 must「一千/十倍」"),
    "R058": (["人工", "订单号"], "理赔页面状态异常需转人工；原 must 含诉求词「材料」"),
    # ── ANSWER 类：must 必须是条款原文词，KB011 生鲜不支持无理由但支持 24 小时内质量问题退款 ──
    "R052": (["24 小时", "质量问题"], "页面未标注口味；答案口径为 KB011 生鲜质量问题退款时效"),
    "R053": (["24 小时", "质量问题"], "页面未标注规格（与 R052 同类）；KB011 生鲜质量问题退款时效"),
}

ap = argparse.ArgumentParser()
ap.add_argument("--dry-run", action="store_true")
args = ap.parse_args()

d = json.loads(EVP.read_text(encoding="utf-8"))
items = {it["id"]: it for it in d["items"]}

print("=" * 78)
print("真实语料集 must 口径修正 —— %d 条" % len(FIX))
print("=" * 78)
changed, errors = 0, []
for iid, (new, reason) in sorted(FIX.items()):
    it = items.get(iid)
    if not it:
        errors.append("%s 不在评测集里" % iid)
        continue
    old = list(it["must"])
    # ── 不变量自校验 ──
    if it["action"] == "ESCALATE":
        bad = [w for w in new if w not in FIELD_WORDS]
        if bad:
            errors.append("%s 是 ESCALATE 条，must 必须是工单字段名，发现 %s" % (iid, bad))
    else:
        bad = [w for w in new if w not in ALL_CONTENT]
        if bad:
            errors.append("%s 是 %s 条，must 必须来自条款 content，发现 %s" % (iid, it["action"], bad))
    if errors:
        continue
    it["must"] = list(new)
    changed += 1
    print("  ✓ %s  %-22s → %-22s  %s" % (iid, str(old), str(new), reason))

if errors:
    print("\n不变量校验失败，未写盘：")
    for e in errors:
        print("  ✗ " + e)
    sys.exit(1)

# ── 修正后全集体检：must 词只剩「条款词」和「工单字段词」两类 ──
left = set()
for it in d["items"]:
    for w in it.get("must", []):
        if w not in ALL_CONTENT and w not in FIELD_WORDS:
            left.add(w)
print("\n共修正 %d 条" % changed)
if left:
    print("修正后仍存在既非条款词、也非工单字段的 must：%s" % sorted(left))
    sys.exit(1)
print("修正后 must 词表体检通过：全部为「条款原文词」或「转人工工单字段词」")

if not args.dry_run:
    meta = d.setdefault("meta", {})
    if not meta.get("must_revision"):
        meta["must_revision"] = {
            "date": "2026-11-30",
            "by": "本人在审核 DeepSeek 交付时做的数据卫生修正（机械可验证部分）",
            "reason": "原 must 混入用户诉求词（一千/十倍/假一赔十/医药费/仅退款/身份证/正品/"
                      "口味/材料/规格），知识库无对应口径，任何合规答案都不会包含，"
                      "等于自动判错。按合成集同一口径修正："
                      "ESCALATE 条 → 转人工工单字段词；ANSWER 条 → 条款原文词。",
            "script": "scripts/fix_real_must.py",
            "items": {i: items[i]["must"] for i in sorted(FIX)},
        }
    EVP.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n已写入 %s" % EVP)
    print("下一步：python build.py  →  python scripts/run_pipeline.py --prompt-version v4 "
          "--model deepseek-flash --dataset real")
else:
    print("（dry-run，未写盘）")
