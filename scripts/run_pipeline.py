# -*- coding: utf-8 -*-
"""一条命令跑完：导出检索上下文 → 调 DeepSeek → 导入评分 → 生成 MD 报告。

这是"可复跑"的关键：指标仍然只在 app.js 里算一份（不重复实现评测逻辑），
但不需要人点浏览器、不需要人导入、不需要人导出报告。

用法：
    python scripts/run_pipeline.py --prompt-version v3 --model deepseek-flash
    python scripts/run_pipeline.py --prompt-version v3 --model deepseek-v4-pro --thinking enabled --effort max
    python scripts/run_pipeline.py --prompt-version v3 --split holdout     # 只跑留出集

产物（都在 results/ 下）：
    results/{日期}_{模型}_{Prompt版本}_{split}.json   ← 模型原始输出 + 运行身份 meta
    results/{日期}_{模型}_{Prompt版本}_{split}.md     ← 评测报告（含指标/混淆矩阵/badcase/完成率）

API Key：环境变量 DEEPSEEK_API_KEY 或项目根目录的 .env。
"""
import argparse
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROMPT_VERSIONS = [k for k in json.loads((ROOT / "data" / "prompts.json").read_text(encoding="utf-8")) if k != "meta"]
EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def free_port(preferred):
    for p in [preferred] + list(range(8900, 8980)):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError("找不到可用端口")


def find_browser():
    for c in EDGE_CANDIDATES:
        if os.path.exists(c):
            return c
    b = shutil.which("msedge") or shutil.which("chrome")
    if b:
        return b
    raise RuntimeError("找不到 Edge/Chrome")


def run(cmd, **kw):
    print("$ " + " ".join(str(c) for c in cmd))
    return subprocess.run(cmd, **kw)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt-version", default=PROMPT_VERSIONS[-1], choices=PROMPT_VERSIONS,
                    help="默认用 prompts.json 里最新的版本")
    ap.add_argument("--model", default="deepseek-flash")
    ap.add_argument("--thinking", default="disabled", choices=["disabled", "enabled"])
    ap.add_argument("--effort", default="high", choices=["low", "high", "max"])
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--split", default="all", choices=["all", "dev", "holdout"])
    ap.add_argument("--dataset", default="synthetic", choices=["synthetic", "real"],
                    help="synthetic=自造评测集；real=真实语料评测集（需先 build）")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--base", default="", help="OpenAI 兼容端点，默认用 DeepSeek 官方")
    ap.add_argument("--port", type=int, default=8777)
    ap.add_argument("--keep-going", action="store_true", help="模型调用失败也继续出报告")
    ap.add_argument("--tag", default="",
                    help="给本次运行加一个后缀，用于同一天跑多轮时不互相覆盖。"
                         "例：--tag r2 → results/20261130_deepseek-flash_v4_all_r2.json。"
                         "注意：run_deepseek.py 默认带 --resume，结果文件已存在时会复用旧输出"
                         "不再调用模型（报告显示「用时 0.0s」）；要真正重跑必须换文件名或删旧文件。")
    args = ap.parse_args()

    stamp = datetime.now().strftime("%Y%m%d")
    ds_tag = "" if args.dataset == "synthetic" else "_" + args.dataset
    tag = "%s_%s_%s_%s%s" % (stamp, args.model, args.prompt_version, args.split, ds_tag)
    if args.tag:
        tag += "_" + args.tag
    ctx_name = "results/ctx_%s.json" % tag
    out_name = "results/%s.json" % tag
    rpt_name = "results/%s.md" % tag
    (ROOT / "results").mkdir(exist_ok=True)

    # ① 导出检索上下文（无头浏览器跑应用里的同一份检索与 Prompt 组装）
    print("\n===== ① 导出检索上下文 =====")
    r = run([sys.executable, str(ROOT / "scripts" / "export_contexts.py"),
             "--prompt-version", args.prompt_version, "--dataset", args.dataset,
             "--out", ctx_name, "--port", str(args.port)])
    if r.returncode != 0:
        print("导出失败，终止")
        return r.returncode

    # ② 调模型
    print("\n===== ② 调用模型 =====")
    cmd = [sys.executable, str(ROOT / "scripts" / "run_deepseek.py"), ctx_name,
           "--out", out_name, "--model", args.model, "--thinking", args.thinking,
           "--effort", args.effort, "--temperature", str(args.temperature),
           "--split", args.split, "--dataset", args.dataset,
           "--workers", str(args.workers), "--resume"]
    if args.base:
        cmd += ["--base", args.base]
    r = run(cmd)
    if r.returncode != 0 and not args.keep_going:
        print("模型调用失败，终止（加 --keep-going 可仍出报告）")
        return r.returncode

    # ③ 无头导入 + 出报告（指标仍然由 app.js 计算）
    print("\n===== ③ 导入评分并生成报告 =====")
    port = free_port(args.port + 1)
    server = subprocess.Popen([sys.executable, str(ROOT / "serve.py")],
                              env=dict(os.environ, TRIAGER_PORT=str(port)),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # Edge 的 user-data-dir 必须按 run 隔离：共用同一个目录时并行跑会互相抢 profile，
    # 表现为无头浏览器直接退出、报告文件不生成。
    profile = ROOT / ("_edge_tmp" + ("_" + args.tag if args.tag else ""))
    try:
        time.sleep(2.0)
        url = ("http://127.0.0.1:%d/index.html#evalrun=import&src=%s&out=%s&prompt=%s&dataset=%s"
               % (port, out_name, rpt_name, args.prompt_version, args.dataset))
        r = run([find_browser(), "--headless=new", "--disable-gpu", "--no-sandbox",
                 "--user-data-dir=" + str(profile), "--hide-scrollbars",
                 "--window-size=1400,900", "--virtual-time-budget=40000", url])
        rpt = ROOT / rpt_name
        if rpt.exists():
            print("\n报告已生成：%s（%d 字节）" % (rpt, rpt.stat().st_size))
        else:
            print("报告未生成，请检查上面的输出")
            return 1
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except Exception:  # noqa: BLE001
            server.kill()
        shutil.rmtree(profile, ignore_errors=True)

    print("\n完成。产物：")
    for n in (ctx_name, out_name, rpt_name):
        print("  " + n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
