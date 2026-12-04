# -*- coding: utf-8 -*-
"""清理本轮产生的临时/中间文件（删除统一走 mavis-trash，可恢复）。

只删明确列出来的临时产物，不碰任何交付物。
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
WS = ROOT.parent
TRASH = pathlib.Path.home() / ".minimax" / "bin" / "mavis-trash.cmd"

TARGETS = [
    ROOT / "results" / "_ab_real_bm25.md",
    ROOT / "results" / "_ab_real_hybrid.md",
    ROOT / "results" / "_ab_synthetic_bm25.md",
    ROOT / "results" / "_ab_synthetic_hybrid.md",
    ROOT / "results" / "_tmp_12315_app.ba267f1b.js",
    ROOT / "results" / "_tmp_12315_config.js",
    ROOT / "results" / "_tmp_blackcat_detail.html",
    ROOT / "results" / "_tmp_blackcat_home.html",
    ROOT / "scripts" / "_peek.py",
    ROOT / "scripts" / "_peek_label.py",
    ROOT / "scripts" / "_restore_real.py",
    WS / "_ab.py",
    WS / "_dbg.py",
    WS / "_dbg2.py",
    WS / "_dbg3.py",
    WS / "_dbg4.py",
    WS / "_t.py",
]


def main():
    exist = [p for p in TARGETS if p.exists()]
    if not exist:
        print("没有需要清理的临时文件")
        return
    for p in exist:
        print("待清理：%s" % p)
    r = subprocess.run([str(TRASH), "--"] + [str(p) for p in exist],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(r.stdout.strip() or r.stderr.strip())
    left = [p for p in exist if p.exists()]
    if left:
        print("仍存在 %d 个：%s" % (len(left), ", ".join(p.name for p in left)))
        sys.exit(1)
    print("清理完成")


if __name__ == "__main__":
    main()
