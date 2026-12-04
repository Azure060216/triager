# -*- coding: utf-8 -*-
"""B-2 第三轮：定位 12315 投诉公示的真实 API 端点 + 黑猫的分类发现入口。"""
import json
import pathlib
import re
import sys

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

import requests  # noqa: E402

H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
     "Accept-Language": "zh-CN,zh;q=0.9"}
TMP = pathlib.Path(__file__).resolve().parent.parent / "results"

# ── ① 12315 config.js ──
for u in ["https://tsgs.12315.cn/static/config.js",
          "https://tsgs.12315.cn/js/app.ba267f1b.js"]:
    try:
        r = requests.get(u, headers=H, timeout=40)
        txt = r.text or ""
        name = u.rsplit("/", 1)[-1]
        (TMP / ("_tmp_12315_" + name)).write_text(txt, encoding="utf-8")
        print("saved", name, r.status_code, len(txt), flush=True)
        if name == "config.js":
            print(txt[:1500], flush=True)
    except Exception as e:  # noqa: BLE001
        print("ERR", u, repr(e)[:160], flush=True)

# ── ② app bundle 里找列表类端点 ──
app = TMP / "_tmp_12315_app.ba267f1b.js"
if app.exists():
    js = app.read_text(encoding="utf-8")
    cands = set()
    for m in re.findall(r'["\']([A-Za-z0-9_\-/]{3,60})["\']', js):
        if re.search(r"(gsxx|list|query|search|page|tousu|complaint|publicity|gs)", m, re.I) \
                and not m.endswith(".js") and not m.startswith("http"):
            cands.add(m)
    print("端点候选 %d 个:" % len(cands), flush=True)
    for c in sorted(cands)[:120]:
        print("  ", c, flush=True)

# ── ③ 黑猫首页的分类入口 ──
try:
    r = requests.get("https://tousu.sina.com.cn/", headers=H, timeout=30)
    html = r.text or ""
    (TMP / "_tmp_blackcat_home.html").write_text(html, encoding="utf-8")
    links = sorted(set(re.findall(r'href="(/[A-Za-z0-9_\-/]*)"', html)))
    print("黑猫首页站内链接:", flush=True)
    for l in links:
        print("  ", l, flush=True)
except Exception as e:  # noqa: BLE001
    print("ERR 黑猫首页", repr(e)[:160], flush=True)
