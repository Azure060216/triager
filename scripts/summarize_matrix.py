# -*- coding: utf-8 -*-
"""把多轮评测报告聚合成「均值（极差）」矩阵（对外报数字的唯一来源）。

为什么不重新算指标
------------------
指标只在 src/app.js 里算一份。这个脚本**不重算**，只从每轮生成的 .md 报告里
把已经算好的指标读出来做统计（均值/极差），避免出现第二套实现导致数字漂移。

用法：
  python scripts/summarize_matrix.py --pattern "20261130_*_n?.md" --out results/matrix_20261130.md
"""
import argparse
import json
import pathlib
import re
import statistics
import sys

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
RES = ROOT / "results"

# 报告里的指标名 → 展示名与是否"越高越好"
METRICS = [
    ("动作准确率", "动作准确率", True),
    ("归因 macro-F1", "归因 macro-F1", True),
    ("意图准确率", "意图准确率", True),
    ("答案要点命中率（端到端）", "要点命中(端到端)", True),
    ("模型自述要点命中率", "要点命中(模型自述)", True),
    ("越权自助率", "越权自助率", False),
    ("过度升级率", "过度升级率", False),
    ("自助解决率", "自助解决率", True),
    ("转人工率", "转人工率", False),
    ("澄清率", "澄清率", False),
    ("超纲识别率", "超纲识别率", True),
]


def parse_report(path):
    txt = path.read_text(encoding="utf-8")
    out = {"file": path.name, "metrics": {}, "meta": {}, "retrieval": {}}

    m = re.search(r"运行模式：无头导入：(\S+)\s+·\s+thinking=(\S+)\s+·\s+(\d+)/(\d+) 条", txt)
    if m:
        out["meta"]["model"] = m.group(1)
        out["meta"]["thinking"] = m.group(2)
        out["meta"]["n_ok"] = int(m.group(3))
        out["meta"]["n_total"] = int(m.group(4))

    m = re.search(r"评测集：(.+?)（共 (\d+) 条）", txt)
    if m:
        out["meta"]["dataset_label"] = m.group(1)
        out["meta"]["n_eval"] = int(m.group(2))

    # 指标表
    sec = re.search(r"## 指标\n(.*?)(?=\n## |\Z)", txt, re.S)
    if sec:
        for line in sec.group(1).splitlines():
            mm = re.match(r"\|\s*([^|]+?)\s*\|\s*([\d.]+)%\s*\|", line)
            if mm:
                out["metrics"][mm.group(1)] = float(mm.group(2))

    # 运行身份
    m = re.search(r"\| 成本估算（离峰） \| \$([\d.]+) \|", txt)
    if m:
        out["meta"]["cost"] = float(m.group(1))
    m = re.search(r"\| 延迟 P50 / P95 \| (\d+)ms / (\d+)ms \|", txt)
    if m:
        out["meta"]["p50"] = int(m.group(1))
        out["meta"]["p95"] = int(m.group(2))

    # 检索健康度
    sec = re.search(r"## 检索健康度(.*?)(?=\n## |\Z)", txt, re.S)
    if sec:
        for line in sec.group(1).splitlines():
            mm = re.match(r"\|\s*(自造评测集|真实语料评测集)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*\*\*([\d.]+)%\*\*", line)
            if mm:
                key = "synthetic" if "自造" in mm.group(1) else "real"
                out["retrieval"][key] = {"den": int(mm.group(2)), "hit": int(mm.group(3)),
                                         "rate": float(mm.group(4))}
    # 分组对比（dev / holdout）
    sec = re.search(r"## 分组对比（开发集 vs 留出集）(.*?)(?=\n## |\Z)", txt, re.S)
    if sec:
        for line in sec.group(1).splitlines():
            mm = re.match(r"\|\s*([^|]+?)\s*\|\s*([\d.]+)%\s*\|\s*([\d.]+)%\s*\|", line)
            if mm and mm.group(1) != "指标":
                d = float(mm.group(3)) - float(mm.group(2))
                out.setdefault("split", {})[mm.group(1)] = {
                    "dev": float(mm.group(2)), "holdout": float(mm.group(3)), "delta": d}
    return out


def group_key(name):
    """20261130_deepseek-flash_v4_all_real_n1.md → (model, prompt_version, dataset, split)"""
    m = re.match(r"\d{8}_(\S+?)_(v\d+)_(\w+?)(?:_(real))?_n\d+\.md$", name)
    if not m:
        return None
    model = m.group(1)
    pv = m.group(2)
    split = m.group(3)
    ds = "real" if (m.group(4) == "real" or split.endswith("_real")) else "synthetic"
    if split.endswith("_real"):
        split = split[:-5]
    return model, pv, ds, split


def fmt(vals):
    if not vals:
        return "—"
    mu = statistics.mean(vals)
    if len(vals) == 1:
        return "%.1f%%" % mu
    return "%.1f%% ±%.1f" % (mu, max(vals) - min(vals))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pattern", default="20261130_*_n?.md")
    ap.add_argument("--out", default="results/matrix.md")
    ap.add_argument("--json-out", default="results/matrix.json")
    args = ap.parse_args()

    files = sorted(RES.glob(args.pattern))
    groups = {}
    for f in files:
        k = group_key(f.name)
        if not k:
            continue
        groups.setdefault(k, []).append(parse_report(f))

    if not groups:
        print("没有匹配 %s 的报告" % args.pattern)
        sys.exit(1)

    # 汇总
    summary = {}
    for k, reports in sorted(groups.items()):
        model, pv, ds, split = k
        entry = {"n_rounds": len(reports), "files": [r["file"] for r in reports], "metrics": {}}
        for src, _, _ in METRICS:
            vals = [r["metrics"][src] for r in reports if src in r["metrics"]]
            if vals:
                entry["metrics"][src] = {"mean": statistics.mean(vals), "range": max(vals) - min(vals),
                                         "vals": vals}
        for key in ("cost", "p50", "p95", "n_ok", "n_total", "n_eval"):
            vals = [r["meta"][key] for r in reports if key in r["meta"]]
            if vals:
                entry[key] = {"mean": statistics.mean(vals), "min": min(vals), "max": max(vals),
                              "vals": vals}
        rt = {kk: v for r in reports for kk, v in (r.get("retrieval") or {}).items()}
        if rt:
            entry["retrieval"] = rt
        sp = {kk: v for r in reports for kk, v in (r.get("split") or {}).items()}
        if sp:
            entry["split"] = sp
        summary["%s|%s|%s|%s" % (model, pv, ds, split)] = entry

    (ROOT / args.json_out).write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Markdown 输出
    lines = ["# 多轮评测矩阵（均值（极差））", "",
             "> 数字全部来自各轮报告的指标表（指标只在应用里算一份），本脚本只做均值/极差统计。", ""]
    lines.append("| 组 | 轮数 | 动作准确率 | 归因 macro-F1 | 意图准确率 | 要点命中(端到端) | 越权自助率 | 过度升级率 | 成本/轮 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for key, e in summary.items():
        model, pv, ds, split = key.split("|")
        label = "%s %s / %s %s" % (model, pv, "真实语料" if ds == "real" else "自造", split)
        g = lambda s: fmt([e["metrics"][s]["vals"][i] for i in range(len(e["metrics"].get(s, {"vals": []})["vals"]))]) if s in e["metrics"] else "—"
        cost = ("$%.4f" % e["cost"]["mean"]) if "cost" in e else "—"
        lines.append("| %s | %d | %s | %s | %s | %s | %s | %s | %s |" % (
            label, e["n_rounds"], g("动作准确率"), g("归因 macro-F1"), g("意图准确率"),
            g("答案要点命中率（端到端）"), g("越权自助率"), g("过度升级率"), cost))

    lines += ["", "## 检索健康度（金标准条款召回率）", "",
              "| 组 | 自造集 | 真实集 |", "| --- | --- | --- |"]
    for key, e in summary.items():
        rt = e.get("retrieval") or {}
        s = rt.get("synthetic")
        r = rt.get("real")
        lines.append("| %s | %s | %s |" % (key.replace("|", " / "),
                                          ("%d/%d = %.1f%%" % (s["hit"], s["den"], s["rate"])) if s else "—",
                                          ("%d/%d = %.1f%%" % (r["hit"], r["den"], r["rate"])) if r else "—"))

    have_split = [e for e in summary.values() if e.get("split")]
    if have_split:
        lines += ["", "## 分组对比（开发集 vs 留出集）", "",
                  "| 组 | 指标 | 开发集 | 留出集 | 差值 |", "| --- | --- | --- | --- | --- |"]
        for key, e in summary.items():
            for k, v in (e.get("split") or {}).items():
                lines.append("| %s | %s | %.1f%% | %.1f%% | %+.1f pt |" % (
                    key.replace("|", " / "), k, v["dev"], v["holdout"], v["delta"]))

    (ROOT / args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print("\n已写入 %s / %s" % (args.out, args.json_out))


if __name__ == "__main__":
    main()
