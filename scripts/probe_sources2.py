# -*- coding: utf-8 -*-
"""B-2 第二轮探测：确认两个口子到底能不能拿到正文。

口子 A：黑猫投诉已知可用的详情页（验证原通道是否仍然通）
口子 B：12315 投诉公示 tsgs.12315.cn —— 从前端 JS bundle 里找真实 API 路径
"""
import json
import pathlib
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


def out(label, obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


# ── 口子 A：黑猫详情页（原语料来源，验证通道是否还通） ──
KNOWN = "[原始链接已移除]"
try:
    r = requests.get(KNOWN, headers=H, timeout=25)
    body = r.text or ""
    out("A. 黑猫详情页", {"status": r.status_code, "len": len(body),
                          "has_content": "complainContent" in body or "投诉内容" in body,
                          "snippet": body[:200].replace("\n", " ")})
except Exception as e:  # noqa: BLE001
    out("A. 黑猫详情页", {"err": repr(e)[:200]})

# ── 口子 A2：黑猫搜索 API 的几种参数组合 ──
CAND = [
    "https://tousu.sina.com.cn/api/index/s?keywords=%E6%89%8B%E6%9C%BA&page_size=10&page=1",
    "[原始链接已移除]",
    "https://tousu.sina.com.cn/api/complaint/list?keywords=%E6%89%8B%E6%9C%BA&page_size=10&page=1",
    "https://tousu.sina.com.cn/api/index/s?keyword=%E6%89%8B%E6%9C%BA&page_size=10&page=1",
    "https://tousu.sina.com.cn/api/complaint/search?keywords=%E6%89%8B%E6%9C%BA",
]
for u in CAND:
    try:
        r = requests.get(u, headers=dict(H, Referer="https://tousu.sina.com.cn/complaint/index",
                                          Accept="application/json, text/plain, */*"), timeout=20)
        out("A2 %s" % u[-58:], {"status": r.status_code, "len": len(r.text),
                               "body": r.text[:260].replace("\n", " ")})
    except Exception as e:  # noqa: BLE001
        out("A2 %s" % u[-58:], {"err": repr(e)[:150]})

# ── 口子 B：12315 公示 —— 抓 HTML 里的 JS bundle，找 API 路径 ──
try:
    r = requests.get("https://tsgs.12315.cn/", headers=H, timeout=25)
    html = r.text or ""
    srcs = re.findall(r'src="([^"]+\.js)"', html)
    out("B. 12315 HTML", {"status": r.status_code, "js_count": len(srcs), "srcs": srcs[:12]})
    apis = set()
    for s in srcs[:12]:
        u = s if s.startswith("http") else "https://tsgs.12315.cn/" + s.lstrip("./")
        try:
            js = requests.get(u, headers=H, timeout=30).text or ""
        except Exception:  # noqa: BLE001
            continue
        for m in re.findall(r'["\'](/?[A-Za-z0-9_\-/]*(?:api|Api|API)[A-Za-z0-9_\-/]*)["\']', js):
            apis.add(m)
    out("B. 12315 API 候选", {"n": len(apis), "apis": sorted(apis)[:60]})
except Exception as e:  # noqa: BLE001
    out("B. 12315 HTML", {"err": repr(e)[:200]})
