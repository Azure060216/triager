# -*- coding: utf-8 -*-
"""无头跑「规则版本 v0 vs v1 对照」与「离线基线的 dev/holdout 拆分」，抓成 JSON。

为什么单独写脚本
----------------
规则对照实验的实现在 src/app.js 的 runCompare() 里，指标也只有那一份实现。
本脚本不去复制它的逻辑，而是**用无头浏览器把页面渲染出来再解析 DOM**，
保证数字和界面上看到的完全一致（不重复实现 = 不会两套实现漂移）。

抓两样东西：
  1) compare 页：v0 / v1 两列指标 + 「v1 修好 N 条 / 改坏 M 条」
  2) offline 页：离线基线（v1 规则）的总体指标 + 开发集 vs 留出集分组对比

用法：
  python scripts/compare_rules.py --dataset synthetic --out results/compare_rules_synthetic.json
"""
import argparse
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import time

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
]


def find_browser():
    for b in BROWSERS:
        if pathlib.Path(b).exists():
            return b
    raise RuntimeError("找不到浏览器")


def free_port(preferred):
    for p in [preferred] + list(range(8900, 8980)):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError("没有可用端口")


def strip_tags(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def fetch_dom(hash_str, port, profile):
    url = "http://127.0.0.1:%d/index.html#%s" % (port, hash_str)
    cmd = [find_browser(), "--headless=new", "--disable-gpu", "--no-sandbox",
           "--user-data-dir=" + str(profile), "--hide-scrollbars",
           "--window-size=1400,1400", "--virtual-time-budget=30000", "--dump-dom", url]
    r = subprocess.run(cmd, capture_output=True, timeout=200)
    return r.stdout.decode("utf-8", errors="replace")


def parse_table(dom, must_have, must_not=()):
    for t in re.findall(r"<table[^>]*class=\"tbl\"[^>]*>(.*?)</table>", dom, re.S):
        if all(k in t for k in must_have) and not any(k in t for k in must_not):
            out = {}
            order = []
            for tr in re.findall(r"<tr>(.*?)</tr>", t, re.S):
                cells = [strip_tags(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S)]
                if len(cells) >= 3 and cells[0] and cells[0] != "指标":
                    out[cells[0]] = cells[1:]
                    order.append(cells[0])
            return out, order
    return None, []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="synthetic", choices=["synthetic", "real"])
    ap.add_argument("--out", default="results/compare_rules.json")
    ap.add_argument("--port", type=int, default=8861)
    args = ap.parse_args()

    port = free_port(args.port)
    server = subprocess.Popen([sys.executable, str(ROOT / "serve.py")],
                              env=dict(os.environ, TRIAGER_PORT=str(port)),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = ROOT / "_edge_tmp_compare"
    shutil.rmtree(profile, ignore_errors=True)
    try:
        time.sleep(2.0)
        dom_cmp = fetch_dom("autoeval=compare&tab=eval&dataset=%s" % args.dataset, port, profile)
        dom_off = fetch_dom("autoeval=offline&tab=eval&dataset=%s" % args.dataset, port, profile)
        dom_mock = fetch_dom("autoeval=mock&tab=eval&dataset=%s" % args.dataset, port, profile)
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except Exception:  # noqa: BLE001
            server.kill()

    # ① v0 / v1 对照表
    cmp_tab, cmp_order = parse_table(dom_cmp, ["v0", "v1"])
    if not cmp_tab:
        print("没找到 v0/v1 对照表（DOM %d 字符）" % len(dom_cmp))
        sys.exit(2)
    m = re.search(r"修好的\s*(\d+)\s*条\s*/\s*改坏的\s*(\d+)\s*条", strip_tags(dom_cmp))
    fixed = int(m.group(1)) if m else None
    broke = int(m.group(2)) if m else None

    # ② 离线基线的总体指标表 + 开发集/留出集分组表
    off_tab, off_order = parse_table(dom_off, ["越权自助率"], ["v0", "v1"])
    split_tab, split_order = parse_table(dom_off, ["开发集", "留出集"])

    # ③ mock 接口（规则型假模型）的指标卡：<div class="metric"><div class="metric-v">x%</div><div class="metric-k">名字</div>
    mock = {}
    for blk in re.findall(r'<div class="metric">(.*?)</div>\s*</div>', dom_mock, re.S) or []:
        v = re.search(r'class="metric-v"[^>]*>([^<]*)', blk)
        k = re.search(r'class="metric-k"[^>]*>([^<]*)', blk)
        if v and k:
            mock[strip_tags(k.group(1))] = strip_tags(v.group(1))

    out = {
        "dataset": args.dataset,
        "compare_v0_v1": {"metrics": cmp_tab, "order": cmp_order, "fixed": fixed, "broke": broke},
        "offline_v1": {"metrics": off_tab, "order": off_order},
        "offline_split": {"metrics": split_tab, "order": split_order},
        "mock_metrics": mock,
    }
    (ROOT / args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("数据集：%s" % args.dataset)
    print("\n【v0 vs v1 规则对照】")
    print("%-16s %-12s %-12s %s" % ("指标", "v0", "v1", "变化"))
    for k in cmp_order:
        v = cmp_tab[k]
        print("%-16s %-12s %-12s %s" % (k, v[0], v[1], v[2] if len(v) > 2 else ""))
    print("v1 修好 %s 条 / 改坏 %s 条" % (fixed, broke))

    if off_tab:
        print("\n【离线基线（v1 规则）总体指标】")
        for k in off_order:
            print("  %-16s %s" % (k, " / ".join(off_tab[k])))
    if split_tab:
        print("\n【离线基线：开发集 vs 留出集】")
        for k in split_order:
            v = split_tab[k]
            print("  %-16s %-12s %-12s %s" % (k, v[0], v[1], v[2] if len(v) > 2 else ""))
    print("\n已写入 %s" % args.out)


if __name__ == "__main__":
    main()
