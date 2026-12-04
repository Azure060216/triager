# -*- coding: utf-8 -*-
"""重拍 preview/ 里的 5 张预览截图（真实界面 + 真实数字）。

为什么要脚本化：本机没有 websocket / playwright 库，所以这里内置一个最小
WebSocket 客户端（RFC 6455 握手 + 帧编解码）直接驱动 Chrome DevTools Protocol，
不额外安装任何依赖。

五张图各自对应一个可核验的画面：
  01-v4-matrix.png             多轮矩阵页的多轮评测矩阵（均值±极差，6 组 × 3 轮）
  02-confusion-matrix.png      真实语料集 v4 的归因混淆矩阵（导入真实模型输出后渲染）
  03-rule-v0-vs-v1.png         规则版本 v0 vs v1 对照实验（新 100 条评测集）
  04-retrieval-recall-ab.png   金标准条款检索召回率 BM25 vs 同义词扩展 + 留一半验证
  05-selfcheck.png             评测脚本自检通过

用法：
  python scripts/shoot_preview.py
"""
import base64
import json
import os
import pathlib
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.request

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "preview"
BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
]
VIEW_W, VIEW_H, SCALE = 1600, 1000, 2


# --------------------------------------------------------------------------
# 最小 WebSocket 客户端（只够跟 CDP 说话：文本帧 + ping/pong + 掩码）
# --------------------------------------------------------------------------
class WS:
    def __init__(self, url):
        assert url.startswith("ws://"), url
        rest = url[len("ws://"):]
        hostport, _, path = rest.partition("/")
        host, _, port = hostport.partition(":")
        self.sock = socket.create_connection((host, int(port)), timeout=40)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            "GET /%s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, hostport, key)
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("握手失败：连接被关闭")
            buf += chunk
        head, _, rest_bytes = buf.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0] + b" ":
            raise RuntimeError("握手失败：%r" % head[:200])
        self.buf = rest_bytes

    def _need(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(1 << 16)
            if not chunk:
                raise RuntimeError("连接被关闭")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _send_frame(self, opcode, payload):
        n = len(payload)
        header = bytearray([0x80 | opcode])
        mask = os.urandom(4)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def send(self, text):
        self._send_frame(0x1, text.encode("utf-8"))

    def recv(self):
        data = b""
        first = None
        while True:
            b0, b1 = self._need(2)
            fin = b0 & 0x80
            opcode = b0 & 0x0F
            masked = b1 & 0x80
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._need(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._need(8))[0]
            mask = self._need(4) if masked else None
            payload = self._need(length) if length else b""
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x9:            # ping → pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:            # pong
                continue
            if opcode == 0x8:            # close
                raise RuntimeError("对端关闭连接")
            if first is None:
                first = opcode
            data += payload
            if fin:
                return first, data


class CDP:
    def __init__(self, ws_url):
        self.ws = WS(ws_url)
        self.seq = 0

    def call(self, method, params=None, timeout=120):
        self.seq += 1
        mid = self.seq
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while True:
            if time.time() > deadline:
                raise RuntimeError("%s 超时" % method)
            opcode, data = self.ws.recv()
            if opcode != 0x1:
                continue
            msg = json.loads(data.decode("utf-8"))
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError("%s -> %s" % (method, msg["error"]))
                return msg.get("result", {})

    def eval(self, expr, await_promise=False):
        r = self.call("Runtime.evaluate", {
            "expression": expr, "returnByValue": True, "awaitPromise": await_promise
        })
        if r.get("exceptionDetails"):
            raise RuntimeError("JS 异常：" + json.dumps(r["exceptionDetails"], ensure_ascii=False)[:600])
        return r.get("result", {}).get("value")


# --------------------------------------------------------------------------
# 环境：本地静态服务 + 无头浏览器 + CDP 端口
# --------------------------------------------------------------------------
def free_port(preferred, span=40):
    for p in [preferred] + list(range(preferred + 1, preferred + span)):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError("没有可用端口")


def wait_http(url, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            time.sleep(0.3)
    return False


def pick_browser():
    b = next((x for x in BROWSERS if pathlib.Path(x).exists()), None)
    if not b:
        raise RuntimeError("找不到 Edge / Chrome")
    return b


# --------------------------------------------------------------------------
# 截图辅助
# --------------------------------------------------------------------------
RECT_JS = """
function __rect(topEl, bottomEl, pad){
  var a = topEl.getBoundingClientRect(), b = bottomEl.getBoundingClientRect();
  var x = Math.min(a.left, b.left), y = Math.min(a.top, b.top);
  var r = Math.max(a.right, b.right), bo = Math.max(a.bottom, b.bottom);
  var p = pad || 14;
  return {x: Math.max(0, x + scrollX - p), y: Math.max(0, y + scrollY - p),
          width: (r - x) + p * 2, height: (bo - y) + p * 2};
}
/* 左对齐版：右边界取底部元素（表格），避免标题是整宽块时把裁剪框撑出大片空白 */
function __rectL(topEl, bottomEl, pad){
  var a = topEl.getBoundingClientRect(), b = bottomEl.getBoundingClientRect();
  var x = Math.min(a.left, b.left), y = Math.min(a.top, b.top);
  var p = pad || 14;
  return {x: Math.max(0, x + scrollX - p), y: Math.max(0, y + scrollY - p),
          width: (b.right - x) + p * 2, height: (b.bottom - y) + p * 2};
}
"""


def shoot(cdp, name, clip, prep=None, prep_await=False):
    if prep:
        cdp.eval(RECT_JS + "\n" + prep, await_promise=prep_await)
    time.sleep(0.6)
    rect = cdp.eval("JSON.stringify(%s)" % clip)
    box = json.loads(rect)
    params = {"format": "png", "captureBeyondViewport": True}
    if box:
        params["clip"] = {"x": box["x"], "y": box["y"], "width": box["width"],
                          "height": box["height"], "scale": 1}
    r = cdp.call("Page.captureScreenshot", params)
    out = OUT_DIR / name
    out.write_bytes(base64.b64decode(r["data"]))
    print("  -> %s  (%.1f KB)" % (name, out.stat().st_size / 1024.0))
    return out


def main():
    browser = pick_browser()
    http_port = free_port(8791)
    cdp_port = free_port(9331)
    profile = ROOT / "_edge_tmp_shot"
    shutil.rmtree(profile, ignore_errors=True)
    OUT_DIR.mkdir(exist_ok=True)

    server = subprocess.Popen([sys.executable, str(ROOT / "serve.py")],
                              env=dict(os.environ, TRIAGER_PORT=str(http_port)),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    edge = subprocess.Popen(
        [browser, "--headless=new", "--disable-gpu", "--no-first-run",
         "--no-default-browser-check", "--disable-features=msEdgeFirstRunExperience",
         "--hide-scrollbars", "--force-device-scale-factor=1",
         "--user-data-dir=" + str(profile), "--window-size=%d,%d" % (VIEW_W, VIEW_H),
         "--remote-debugging-port=%d" % cdp_port, "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    cdp = None
    try:
        if not wait_http("http://127.0.0.1:%d/json/version" % cdp_port, timeout=40):
            raise RuntimeError("浏览器调试端口没起来")
        if not wait_http("http://127.0.0.1:%d/index.html" % http_port, timeout=40):
            raise RuntimeError("本地服务没起来")
        with urllib.request.urlopen("http://127.0.0.1:%d/json/list" % cdp_port, timeout=10) as r:
            targets = json.loads(r.read().decode("utf-8"))
        page = next((t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
        if not page:
            raise RuntimeError("找不到可调试的页面目标")
        cdp = CDP(page["webSocketDebuggerUrl"])
        cdp.call("Page.enable")
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": VIEW_W, "height": VIEW_H, "deviceScaleFactor": SCALE, "mobile": False})

        base = "http://127.0.0.1:%d/index.html" % http_port

        def load(hash_=""):
            cdp.call("Page.navigate", {"url": base + hash_})
            end = time.time() + 40
            while time.time() < end:
                try:
                    st = cdp.eval("document.readyState")
                    ok = cdp.eval("typeof switchTab === 'function'")
                    if st == "complete" and ok:
                        return True
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(0.3)
            raise RuntimeError("页面没加载好")

        print("拍摄中（%s）" % browser)
        OUT_DIR.mkdir(exist_ok=True)

        # 01 多轮评测矩阵（v4 等 6 组 × 3 轮，均值±极差）
        load()
        shoot(cdp, "01-v4-matrix.png",
              "__rect(document.querySelector('#mxOut .sub-title'), document.querySelector('#mxOut table'), 14)",
              prep="switchTab('matrix');")

        # 02 归因混淆矩阵：导入真实模型 v4 在真实语料集上的输出后渲染
        load()
        shoot(cdp, "02-confusion-matrix.png",
              "__rectL(document.querySelector('#errOut .sub-title'), document.querySelector('#errOut table'), 14)",
              prep=("(async function(){"
                    "STATE.dataset='real';"
                    "var d=await (await fetch('results/20261130_deepseek-flash_v4_all_real_n1.json')).json();"
                    "applyImportedOutputs(d,'截图：真实模型 deepseek-flash / v4 / 真实语料集');"
                    "switchTab('errors');"
                    "return 'ok';})()"),
              prep_await=True)

        # 03 规则版本 v0 vs v1 对照实验
        load()
        shoot(cdp, "03-rule-v0-vs-v1.png",
              "__rect(document.querySelectorAll('#cmpOut .sub-title')[0], document.querySelectorAll('#cmpOut .sub-title')[1] || document.querySelector('#cmpOut .badlist'), 14)",
              prep="runCompare(); switchTab('eval');")

        # 04 检索健康度：BM25 vs 同义词扩展 + 留一半验证
        load()
        shoot(cdp, "04-retrieval-recall-ab.png",
              "__rect(document.querySelectorAll('#mxOut .sub-title')[1], document.querySelectorAll('#mxOut .note')"
              "[document.querySelectorAll('#mxOut .note').length - 1], 14)",
              prep="switchTab('matrix');")

        # 05 评测脚本自检（以金标准为预测，指标应全 100%）
        load()
        shoot(cdp, "05-selfcheck.png",
              "__rect(document.querySelector('#evalOut .selfcheck'), document.querySelector('#evalOut .selfcheck'), 4)",
              prep="runEval('gold'); switchTab('eval');")

        print("完成")
        return 0
    finally:
        if cdp is not None:
            try:
                cdp.ws.sock.close()
            except Exception:  # noqa: BLE001
                pass
        for p in (edge, server):
            try:
                p.terminate()
                p.wait(timeout=10)
            except Exception:  # noqa: BLE001
                try:
                    p.kill()
                except Exception:  # noqa: BLE001
                    pass
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
