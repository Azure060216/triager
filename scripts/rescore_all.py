# -*- coding: utf-8 -*-
"""把一批结果文件全部按当前金标准重算（只重算，不调模型）。

为什么需要
----------
金标准在评测跑完之后又做了修正（双模型独立标注 + 本人仲裁）。模型输出是**逐字未变**的，
所以只要用当前金标准重算一遍报告即可——这样能把"改口径"与"模型漂移"彻底隔离开，
也省掉重新调用模型的钱。

用法：
  python scripts/rescore_all.py --pattern "20261130_*_n?.json" --dataset auto
"""
import argparse
import pathlib
import re
import subprocess
import sys

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pattern", default="20261130_*_n?.json")
    ap.add_argument("--dataset", default="auto", choices=["auto", "synthetic", "real"])
    ap.add_argument("--port", type=int, default=8871)
    args = ap.parse_args()

    files = sorted(p for p in (ROOT / "results").glob(args.pattern)
                   if not p.name.startswith("ctx_"))
    if not files:
        print("没有匹配 %s 的结果文件" % args.pattern)
        return 1

    ok, bad = 0, []
    port = args.port
    for f in files:
        ds = args.dataset
        if ds == "auto":
            ds = "real" if "_real" in f.name else "synthetic"
        out = f.with_suffix(".md")
        cmd = [sys.executable, str(ROOT / "scripts" / "rescore.py"),
               "--src", "results/" + f.name, "--out", "results/" + out.name,
               "--prompt-version", "v4", "--dataset", ds, "--port", str(port)]
        port += 1
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=str(ROOT))
        line = (r.stdout or "").strip().splitlines()
        last = line[-1] if line else ""
        # 用 ASCII 标记判成败：中文经过管道会受子进程控制台编码影响，不可靠
        if "REPORT_OK" in (r.stdout or ""):
            ok += 1
            print("  ✓ %-52s %s" % (f.name, last))
        else:
            bad.append(f.name)
            print("  ✗ %-52s %s" % (f.name, last))
            if r.stderr:
                print("     " + (r.stderr.strip().splitlines() or [""])[-1])

    print("\n重算完成：%d / %d 成功" % (ok, len(files)))
    if bad:
        print("失败：%s" % ", ".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
