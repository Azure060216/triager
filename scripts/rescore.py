# -*- coding: utf-8 -*-
"""只重算指标，不调模型：用已有的模型输出 + 当前的评测集金标准，重新生成报告。

用途：评测集金标准被修正后（例如 must 关键词口径对齐），想量化"改动对分数的影响"，
必须保证模型输出逐字不变——否则分不清是口径变了还是模型重跑漂移了。
本脚本只做 run_pipeline.py 的第 ③ 步（无头导入 + 出报告），不重新调用模型。

用法：
    python scripts/rescore.py --src results/20261127_deepseek-flash_v4_all_real.json \
        --out results/20261127_deepseek-flash_v4_all_real_rescore.md \
        --prompt-version v4 --dataset real

指标仍然由 app.js 计算（不重复实现评测逻辑），与 run_pipeline.py 的第 ③ 步同一路径。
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
    # 被父脚本（rescore_all.py）管道调用时，父进程按 UTF-8 读子进程输出；
    # 若这里沿用控制台的 GBK，中文会被读成问号、父脚本的成败判定就会误报。
    # 所以：管道 → UTF-8；交互终端 → 保持控制台编码（GBK），否则终端里中文变乱码。
    if sys.stdout.isatty():
        sys.stdout.reconfigure(errors="replace")
    else:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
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
    for p in EDGE_CANDIDATES:
        if os.path.exists(p):
            return p
    b = shutil.which("msedge") or shutil.which("chrome")
    if b:
        return b
    raise RuntimeError("找不到 Edge/Chrome")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="已有的模型输出 json（results/ 下）")
    ap.add_argument("--out", required=True, help="输出的报告 md 路径")
    ap.add_argument("--prompt-version", default="v4")
    ap.add_argument("--dataset", default="real", choices=["synthetic", "real"])
    ap.add_argument("--port", type=int, default=8791)
    args = ap.parse_args()

    src = ROOT / args.src if not os.path.isabs(args.src) else pathlib.Path(args.src)
    out = ROOT / args.out if not os.path.isabs(args.out) else pathlib.Path(args.out)
    if not src.exists():
        print("找不到输入结果文件：%s" % src)
        return 1

    n = 0
    try:
        d = json.loads(src.read_text(encoding="utf-8"))
        n = len(d.get("results", d.get("items", [])))
    except Exception:  # noqa: BLE001
        pass
    print("重评分输入：%s（%d 条模型输出，不重新调用模型）" % (src.name, n))

    port = free_port(args.port)
    server = subprocess.Popen([sys.executable, str(ROOT / "serve.py")],
                              env=dict(os.environ, TRIAGER_PORT=str(port)),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = ROOT / "_edge_tmp_rescore"
    try:
        time.sleep(2.0)
        url = ("http://127.0.0.1:%d/index.html#evalrun=import&src=%s&out=%s&prompt=%s&dataset=%s"
               % (port, args.src, args.out, args.prompt_version, args.dataset))
        subprocess.run([find_browser(), "--headless=new", "--disable-gpu", "--no-sandbox",
                        "--user-data-dir=" + str(profile), "--hide-scrollbars",
                        "--window-size=1400,900", "--virtual-time-budget=40000", url])
        if out.exists():
            print("REPORT_OK")   # ASCII 标记：给父脚本做成败判定用（不依赖中文编码）
            print("报告已生成：%s（%d 字节）" % (out, out.stat().st_size))
            return 0
        print("报告未生成")
        return 1
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except Exception:  # noqa: BLE001
            server.kill()
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
