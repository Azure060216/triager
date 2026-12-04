# -*- coding: utf-8 -*-
"""统一真实语料评测集里"金标准引用了哪条 KB 条款"的写法，让检索召回率的分母是干净的。

为什么需要
----------
第 12 项指标「金标准条款检索召回率」的分母 = **note 里写了 KBxxx 的条目**。
这条约定没有脚本保障，导致分母是脏的（实测原 68 条）：

  · R061 是 ESCALATE（转人工），note 里却有「KB016」→ 被误算进分母。
    ESCALATE 的正确答案是"这条知识库没有/不该由检索来答"，把它算进"检索该命中哪条"
    的分母，等于要求模型去检索一条它本来就该拒答的条款 —— 分母脏、指标偏严。
  · R051 / R052 / R053 是 ANSWER，note 里写的是「KB 未覆盖…」而没有具体条款号 →
    本该进分母却没进。

规范化规则（**最小改动**，不重写人工写好的说明文字）
------------------------------------------------------
1) action=ANSWER
   · note 里已经有 KBxxx → **原样保留**（人工标注过的引用不动）
   · note 里没有 KBxxx → 按 must 词在条款原文里的命中，补上应引用的条款（最多 2 条）
   · note 里孤立的「KB」二字 → 改成「知识库」（读起来通顺，且不会被当成条款号）
2) action=ESCALATE / CLARIFY
   · 「KB020」「KB017/KB038」这类条款引用 → 换成「相关条款」
   · 孤立的「KB」→ 换成「知识库」
   这类条目的正确答案不是"检索到某条"，而是"识别出知识库没有这条口径并转人工"，
   留在分母里会要求模型去检索它本该拒答的条款。

只改 note 的 KB 引用部分，不动 intent/attr/action/must/hard/q/split —— 那些是判断题，不在本脚本范围。
脚本幂等：再跑一次输出不变。支持 --dry-run。

用法：python scripts/normalize_real_kb_cite.py [--dry-run]
"""
import argparse
import json
import pathlib
import re
import shutil
import sys

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
KB = json.loads((ROOT / "data" / "knowledge.json").read_text(encoding="utf-8"))
EVP = ROOT / "data" / "eval_set_real.json"
KB_ID_RE = re.compile(r"KB\d{3}")
# 条款引用可能是 "KB020"，也可能是 "KB017/KB038"，还可能是手误写成 "KB005/006"
KB_REF_RE = re.compile(r"KB\d{3}(?:/(?:KB)?\d{3})*")
KB_BARE_RE = re.compile(r"KB(?!\d)")


def cited_for(item):
    """按 must 词在条款原文里的命中情况，挑出应该引用的条款。"""
    must = [w for w in (item.get("must") or []) if w and w != "人工"]
    if not must:
        return []
    scored = []
    for e in KB["entries"]:
        hits = sum(1 for w in must if w in e["content"])
        if hits:
            scored.append((hits, e["id"]))
    if not scored:
        return []
    best = max(s for s, _ in scored)
    return sorted({i for s, i in scored if s == best})[:2]


def tidy(text):
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\s+([，。、；：）])", r"\1", text)
    text = re.sub(r"([（])\s+", r"\1", text)
    # 「知识库 无…」「相关条款 仅…」里的空格去掉，读起来才通
    text = re.sub(r"(知识库|相关条款)\s+(?=[\u4e00-\u9fa5])", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text


def normalize_note(item):
    note = item.get("note") or ""
    if item["action"] == "ANSWER":
        note = KB_BARE_RE.sub("知识库", note)
        if KB_ID_RE.search(note):
            return tidy(note), KB_ID_RE.findall(note)
        ids = cited_for(item)
        if not ids:
            return tidy(note), []
        return tidy(" ".join(ids) + " " + note), ids
    # ESCALATE / CLARIFY：把条款引用换成中性表述
    note = KB_REF_RE.sub("相关条款", note)
    note = KB_BARE_RE.sub("知识库", note)
    return tidy(note), []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    d = json.loads(EVP.read_text(encoding="utf-8"))
    changed = []
    for it in d["items"]:
        new_note, ids = normalize_note(it)
        if new_note != it["note"]:
            changed.append((it["id"], it["action"], it["note"], new_note, ids))
            it["note"] = new_note

    print("=" * 74)
    print("真实集 KB 引用规范化：%d 条需要改（共 %d 条）" % (len(changed), len(d["items"])))
    print("=" * 74)
    for iid, act, old, new, ids in changed:
        print("  %s [%s] → %s" % (iid, act, new[:96]))

    ans_all = sum(1 for it in d["items"] if it["action"] == "ANSWER")
    ans_with = sum(1 for it in d["items"] if it["action"] == "ANSWER" and KB_ID_RE.search(it["note"] or ""))
    esc_with = sum(1 for it in d["items"] if it["action"] != "ANSWER" and KB_ID_RE.search(it["note"] or ""))
    print("\n规范化后：")
    print("  ANSWER 条目带条款引用：%d / %d" % (ans_with, ans_all))
    print("  ESCALATE/CLARIFY 误带条款引用：%d" % esc_with)
    print("  → 检索召回率的分母 = %d" % ans_with)

    if args.dry_run:
        print("\n--dry-run，未写盘")
        return
    if not changed:
        print("\n无需改动（幂等）")
        return
    bak = EVP.with_suffix(".json.bak_kbcite_20261130")
    shutil.copy2(EVP, bak)
    d.setdefault("meta", {})["kb_cite_normalization"] = {
        "date": "2026-11-30",
        "rule": "ANSWER 条目 note 引用其 must 词所在条款（已有引用则保留）；"
                "ESCALATE/CLARIFY 条目不引用条款号。"
                "这是第 12 项指标「金标准条款检索召回率」的分母约定。",
        "script": "scripts/normalize_real_kb_cite.py",
    }
    EVP.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n已写盘，备份：%s" % bak.name)


if __name__ == "__main__":
    main()
