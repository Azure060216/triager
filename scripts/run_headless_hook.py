# -*- coding: utf-8 -*-
"""跑应用里的无头 JSON 钩子并把结果存成文件。

可用钩子（加在 index.html 的 hash 上）：
  rhab=1     检索侧 A/B：BM25 vs BM25+同义词扩展，两套评测集的条款召回率
  synsplit=1 同义词词典的「留一半验证」（泛化检验，含过拟合风险量化）
  selftest=import  评测器自检（以金标准为预测，指标应全为 100%）

用法：
  python scripts/run_headless_hook.py --hook "rhab=1" --out results/retrieval_ab.json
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


def free_port(preferred):
    for p in [preferred] + list(range(8900, 8980)):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError("没有可用端口")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hook", required=True, help='例如 "rhab=1" 或 "synsplit=1"')
    ap.add_argument("--out", required=True)
    ap.add_argument("--port", type=int, default=8875)
    args = ap.parse_args()

    browser = next((b for b in BROWSERS if pathlib.Path(b).exists()), None)
    if not browser:
        print("找不到浏览器")
        return 1

    port = free_port(args.port)
    server = subprocess.Popen([sys.executable, str(ROOT / "serve.py")],
                              env=dict(os.environ, TRIAGER_PORT=str(port)),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = ROOT / ("_edge_tmp_hook_" + re.sub(r"\W+", "_", args.hook))
    shutil.rmtree(profile, ignore_errors=True)
    try:
        time.sleep(2.0)
        url = "http://127.0.0.1:%d/index.html#%s" % (port, args.hook)
        r = subprocess.run([browser, "--headless=new", "--disable-gpu", "--no-sandbox",
                            "--user-data-dir=" + str(profile), "--hide-scrollbars",
                            "--window-size=1400,1200", "--virtual-time-budget=30000",
                            "--dump-dom", url], capture_output=True, timeout=200)
        dom = r.stdout.decode("utf-8", errors="replace")
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except Exception:  # noqa: BLE001
            server.kill()
        shutil.rmtree(profile, ignore_errors=True)

    # 钩子把 JSON 放在 <pre> 里
    m = re.search(r"<pre[^>]*>(.*?)</pre>", dom, re.S)
    if not m:
        print("页面里没找到 <pre>，DOM 长度 %d" % len(dom))
        print(dom[:600])
        return 1
    text = m.group(1)
    text = (text.replace("&quot;", '"').replace("&amp;", "&")
            .replace("&lt;", "<").replace("&gt;", ">").replace("&#39;", "'"))
    try:
        obj = json.loads(text)
    except Exception as e:  # noqa: BLE001
        print("解析失败：%s\n前 600 字：%s" % (e, text[:600]))
        return 1

    outp = ROOT / args.out
    outp.parent.mkdir(parents=True, exist_ok=True)
    outp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(obj, ensure_ascii=False, indent=2))
    print("已写入 %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
