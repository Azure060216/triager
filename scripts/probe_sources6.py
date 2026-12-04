# -*- coding: utf-8 -*-
"""黑猫 sitemap 发现：找到按品类/时间分片的 sitemap 入口，用于补非生鲜品类。"""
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
B = "https://tousu.sina.com.cn"

for path in ["/sitemap/index", "/sitemap/", "/sitemap/index?page=1"]:
    try:
        r = requests.get(B + path, headers=H, timeout=30)
        html = r.text or ""
        print("=== %s  %s  len=%d" % (path, r.status_code, len(html)), flush=True)
        links = sorted(set(re.findall(r'href="([^"]+)"', html)))
        for l in links[:60]:
            print("   ", l, flush=True)
        # sitemap xml 索引
        for m in re.findall(r'<loc>([^<]+)</loc>', html)[:40]:
            print("  LOC", m, flush=True)
    except Exception as e:  # noqa: BLE001
        print("ERR", path, repr(e)[:160], flush=True)
