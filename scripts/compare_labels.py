# -*- coding: utf-8 -*-
"""比较两份独立标注的一致性（量化"金标准本身有多稳"）。

为什么需要
----------
真实语料集的金标准由 AI 标注，**标注方和被测模型是同一个模型家族**——这构成一个
必须写明的循环性风险：标注方可能把"它自己会怎么答"当成标准答案。
一个便宜的缓解办法是**换一个独立模型再标一遍**，然后报告两者的一致率：
一致率高 → 这批金标准的口径是稳的（不是某一个模型的偏好）；不一致 → 说明这些条目
本来就该由人拍板，我在材料里单独列出。

用法：
  python scripts/compare_labels.py --a data/eval_set_real_new_labeled.json \
      --b data/eval_set_real_new_labeled_pro.json
"""
import argparse
import json
import pathlib
import sys
from collections import Counter

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent


def load(p):
    d = json.loads((ROOT / p).read_text(encoding="utf-8"))
    return {it["id"]: it for it in (d if isinstance(d, list) else d["items"])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", default="data/eval_set_real_new_labeled.json")
    ap.add_argument("--b", default="data/eval_set_real_new_labeled_pro.json")
    ap.add_argument("--out", default="results/label_agreement.json")
    args = ap.parse_args()

    A, B = load(args.a), load(args.b)
    ids = sorted(set(A) & set(B))
    if not ids:
        print("没有共同条目")
        sys.exit(1)

    n = len(ids)
    agree_intent = sum(1 for i in ids if A[i]["intent"] == B[i]["intent"])
    agree_attr = sum(1 for i in ids if A[i]["attr"] == B[i]["attr"])
    agree_action = sum(1 for i in ids if A[i]["action"] == B[i]["action"])
    agree_all = sum(1 for i in ids
                    if (A[i]["intent"], A[i]["attr"], A[i]["action"]) == (B[i]["intent"], B[i]["attr"], B[i]["action"]))
    must_same = sum(1 for i in ids if set(A[i]["must"]) == set(B[i]["must"]))
    must_overlap = sum(len(set(A[i]["must"]) & set(B[i]["must"])) for i in ids) / max(1, sum(len(A[i]["must"]) for i in ids))

    dis = [{"id": i, "q": A[i]["_source_text"][:70],
            "A": [A[i]["intent"], A[i]["attr"], A[i]["action"], A[i]["must"]],
            "B": [B[i]["intent"], B[i]["attr"], B[i]["action"], B[i]["must"]]}
           for i in ids
           if (A[i]["intent"], A[i]["attr"], A[i]["action"]) != (B[i]["intent"], B[i]["attr"], B[i]["action"])]

    out = {
        "n": n,
        "agree_intent": {"n": agree_intent, "rate": agree_intent / n},
        "agree_attr": {"n": agree_attr, "rate": agree_attr / n},
        "agree_action": {"n": agree_action, "rate": agree_action / n},
        "agree_all3": {"n": agree_all, "rate": agree_all / n},
        "must_identical": {"n": must_same, "rate": must_same / n},
        "must_overlap_rate": must_overlap,
        "disagreements": dis,
        "attr_a": dict(Counter(A[i]["attr"] for i in ids)),
        "attr_b": dict(Counter(B[i]["attr"] for i in ids)),
        "action_a": dict(Counter(A[i]["action"] for i in ids)),
        "action_b": dict(Counter(B[i]["action"] for i in ids)),
    }
    (ROOT / args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("共同条目 %d 条" % n)
    print("  意图一致      %d/%d = %.1f%%" % (agree_intent, n, 100 * agree_intent / n))
    print("  归因一致      %d/%d = %.1f%%" % (agree_attr, n, 100 * agree_attr / n))
    print("  动作一致      %d/%d = %.1f%%" % (agree_action, n, 100 * agree_action / n))
    print("  三项全一致    %d/%d = %.1f%%" % (agree_all, n, 100 * agree_all / n))
    print("  must 完全相同 %d/%d = %.1f%%" % (must_same, n, 100 * must_same / n))
    print("  must 词重叠率 %.1f%%" % (100 * must_overlap))
    print("\n不一致 %d 条：" % len(dis))
    for d in dis[:25]:
        print("  %s %s" % (d["id"], d["q"]))
        print("     A: %s" % " / ".join(map(str, d["A"])))
        print("     B: %s" % " / ".join(map(str, d["B"])))
    print("\n已写入 %s" % args.out)


if __name__ == "__main__":
    main()
