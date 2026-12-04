# -*- coding: utf-8 -*-
"""把「扩样前的旧结果」归档到 results/history/，保持 results/ 顶层只有当前金标准的结果。

为什么需要
----------
2026-11-30 晚，评测集从「自造 76 + 真实 68」扩到「自造 100 + 真实 108」，金标准也随之
修正（must 口径、跨集冲突、双标仲裁、KB 引用规范化）。扩样前的结果文件对应的是**旧金标准**，
留在 results/ 顶层会让 `scripts/verify_results.py` 用新金标准去对账旧报告，必然报不一致——
那不是新结果有问题，是新旧口径混在一起了。

归档规则：只搬名字里**不含 _n1/_n2/_n3 轮次标签**的旧结果；当前这轮的结果原地不动。
搬完在 history/README.md 里追加一行说明。

用法：python scripts/archive_old_results.py [--dry-run]
"""
import argparse
import pathlib
import re
import shutil
import sys

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
RES = ROOT / "results"
HIST = RES / "history"

# 本轮（2026-11-30 晚）的新结果：tag 形如 _n1/_n2/_n3
KEEP_ROUNDS = re.compile(r"_n[123](\.|$)")
# 本轮的辅助产物（不是模型结果，但也属于当前口径，不能归档）
KEEP_FILES = {
    "matrix_20261130.md", "matrix_20261130.json",
    "compare_rules_synthetic.json",
    "retrieval_ab.json", "synsplit.json", "label_agreement.json",
    "probe_sources.json",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    HIST.mkdir(exist_ok=True)
    moved = []
    for p in sorted(RES.glob("*")):
        if p.is_dir() or p.name.startswith("_"):
            continue
        if KEEP_ROUNDS.search(p.name):
            continue                      # 本轮结果，不动
        if p.name in ("README.md",):
            continue
        if p.name in KEEP_FILES:
            continue
        moved.append(p)

    print("将归档 %d 个文件到 results/history/" % len(moved))
    for p in moved:
        print("   %s" % p.name)
    if args.dry_run:
        return

    for p in moved:
        dst = HIST / p.name
        if dst.exists():
            dst.unlink()
        shutil.move(str(p), str(dst))

    # 在 history/README.md 追加说明
    rp = HIST / "README.md"
    note = [
        "",
        "---",
        "",
        "## 2026-11-30 晚：评测集扩样前的结果（已归档）",
        "",
        "评测集从「自造 76 条 + 真实语料 68 条」扩到「自造 100 条 + 真实语料 108 条」，",
        "金标准同时做了四类修正（must 口径、跨集冲突、双模型独立标注 + 本人仲裁、KB 引用规范化）。",
        "本目录里的文件对应的是**旧金标准与旧检索配置（纯 BM25）**，与当前 `results/` 顶层的结果不可直接比较。",
        "",
        "| 文件 | 说明 |",
        "| --- | --- |",
        "| `20261127_*` | 2026-11-27 的 v2/v3/v4 首轮结果（自造 76 条、真实 68 条，纯 BM25 检索） |",
        "| `20261130_*_r1/r2/r3`、`20261130_*_all.json` | 2026-11-30 扩样前的 3 轮重复性实验（同一套旧金标准） |",
        "| `ctx_*` | 上述各次运行导出的检索上下文 |",
        "",
        "复现当前口径请看 `results/` 顶层的 `20261130_*_n1/n2/n3`（4 组 × 3 轮），",
        "以及 `results/matrix_20261130.md`（均值±极差矩阵）。",
        "",
    ]
    txt = rp.read_text(encoding="utf-8") if rp.exists() else "# results/history —— 历史报告归档\n"
    rp.write_text(txt.rstrip() + "\n" + "\n".join(note), encoding="utf-8")
    print("\n已归档 %d 个文件，history/README.md 已追加说明" % len(moved))


if __name__ == "__main__":
    main()
