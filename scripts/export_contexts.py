# -*- coding: utf-8 -*-
"""一条命令导出检索上下文（无需人工点浏览器）。

原理：起本地服务 → 用无头 Edge 打开一个带 #dumpctx 的 URL → 页面里跑应用的检索与 Prompt 组装
（与应用按钮完全同一份代码，不存在两套实现的漂移）→ 页面把结果 POST 回 /api/save_json 落盘。

用法：
    python scripts/export_contexts.py --prompt-version v3
    python scripts/export_contexts.py --prompt-version v1 --out ctx_v1.json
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

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
# Prompt 版本从 data/prompts.json 动态读取，避免脚本里再写死一份清单（和模板漂移是同一类坑）
PROMPT_VERSIONS = [k for k in json.loads((ROOT / "data" / "prompts.json").read_text(encoding="utf-8")) if k != "meta"]
EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def free_port(preferred):
    for p in [preferred] + list(range(8900, 8960)):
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
    raise RuntimeError("找不到 Edge/Chrome，无法无头导出")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt-version", default=PROMPT_VERSIONS[-1], choices=PROMPT_VERSIONS,
                    help="默认用 prompts.json 里最新的版本")
    ap.add_argument("--dataset", default="synthetic", choices=["synthetic", "real"],
                    help="synthetic=自造评测集；real=真实语料评测集（需先 build）")
    ap.add_argument("--out", default="")
    ap.add_argument("--port", type=int, default=8777)
    ap.add_argument("--timeout", type=int, default=90)
    args = ap.parse_args()

    suffix = "" if args.dataset == "synthetic" else "_" + args.dataset
    out_name = args.out or ("retrieval_contexts_%s%s.json" % (args.prompt_version, suffix))
    out_path = ROOT / out_name
    if out_path.exists():
        out_path.unlink()

    port = free_port(args.port)
    browser = find_browser()
    server = subprocess.Popen(
        [sys.executable, str(ROOT / "serve.py")],
        env=dict(os.environ, TRIAGER_PORT=str(port)),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    # Edge 的 user-data-dir 必须按 run 隔离：共用同一个目录时并行跑会互相抢 profile
    slug = out_name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    profile = ROOT / ("_edge_tmp_" + slug)
    try:
        time.sleep(2.0)
        url = ("http://127.0.0.1:%d/index.html#dumpctx=/api/save_json&name=%s&prompt=%s&dataset=%s"
               % (port, out_name, args.prompt_version, args.dataset))
        cmd = [browser, "--headless=new", "--disable-gpu", "--no-sandbox",
               "--user-data-dir=" + str(profile), "--hide-scrollbars",
               "--window-size=1400,900", "--virtual-time-budget=25000", url]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=args.timeout + 30)

        deadline = time.time() + args.timeout
        while time.time() < deadline:
            if out_path.exists() and out_path.stat().st_size > 100:
                break
            time.sleep(0.5)
        if not out_path.exists():
            print("导出失败：%s 未生成（可用 --timeout 加大等待）" % out_path)
            return 1
        import json
        data = json.loads(out_path.read_text(encoding="utf-8"))
        print("导出完成：%s（%d 条，prompt=%s）" % (out_path, len(data), args.prompt_version))
        print("下一步：python scripts/run_deepseek.py %s --model deepseek-flash" % out_name)
        return 0
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except Exception:  # noqa: BLE001
            server.kill()
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
