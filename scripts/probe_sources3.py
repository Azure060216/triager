# -*- coding: utf-8 -*-
"""探黑猫投诉详情页：① 找到正文字段；② 找到能翻出「更多新条目」的入口。"""
import json
import re
import sys

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

import requests  # noqa: E402

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")
H = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}

URL = "[原始链接已移除]"
r = requests.get(URL, headers=H, timeout=30)
html = r.text or ""
print("status", r.status_code, "len", len(html), flush=True)

# ① 正文可能在 JSON-LD / __INITIAL_STATE__ / window 变量里
for pat in [r'"complainContent"\s*:\s*"(.*?)"', r'"content"\s*:\s*"(.{50,}?)"',
            r'complainContent[^>]*>(.{50,}?)</', r'<div class="ts-b-content"[^>]*>(.*?)</div>']:
    m = re.search(pat, html, re.S)
    if m:
        print("PATTERN", pat[:40], "->", m.group(1)[:200].replace("\\n", " "), flush=True)

# ② 页面里出现的所有站内 ajax 路径
apis = sorted(set(re.findall(r'["\'](/api/[A-Za-z0-9_\-/]*)["\']', html)))
print("api paths:", apis, flush=True)

# ③ 所有「同类/更多」链接里的 complaint id
ids = sorted(set(re.findall(r'/complaint/view/(\d+)', html)))
print("complaint ids on page:", len(ids), ids[:20], flush=True)

# ④ 分类/列表页入口
links = sorted(set(re.findall(r'href="(/complaint/[^"]{0,80})"', html)))
print("complaint links:", links[:40], flush=True)

# ⑤ script src
print("js:", re.findall(r'src="([^"]+\.js[^"]*)"', html)[:20], flush=True)
