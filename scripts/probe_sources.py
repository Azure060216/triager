# -*- coding: utf-8 -*-
"""探测可用的公开投诉语料源（只做连通性/结构探测，不写业务数据）。

用途：真实语料集目前只覆盖黑猫投诉一家 + 品类偏生鲜，本脚本用于确认
「还剩哪些源在本机环境能抓通」，为 B-2 决定是扩样还是如实报告提供可复跑证据。
"""
import json
import sys
import urllib.parse

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

import requests  # noqa: E402

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")

TARGETS = [
    # (标签, URL, 是否带 Referer)
    ("黑猫 robots", "https://tousu.sina.com.cn/robots.txt", False),
    ("黑猫 分类列表页", "https://tousu.sina.com.cn/complaint/index?keywords=%E5%AE%A0%E7%89%A9", True),
    ("黑猫 搜索API", "https://tousu.sina.com.cn/api/index/s?keywords=%E5%AE%A0%E7%89%A9&page_size=10&page=1", True),
    ("黑猫 投诉公示API", "https://tousu.sina.com.cn/api/complaint/list?page_size=10&page=1", True),
    ("12315 公示 SPA", "https://tsgs.12315.cn/", False),
    ("12315 公示 数据API", "https://tsgs.12315.cn/api/gsxx/queryList?page=1&size=10", True),
    ("消费保 首页", "https://315.100ec.cn/", False),
    ("消费保 投诉列表", "https://315.100ec.cn/tousu/", False),
    ("中国消协", "https://www.cca.org.cn/", False),
    ("国家市场监管总局", "https://www.samr.gov.cn/", False),
    ("应用宝 应用页", "https://sj.qq.com/appdetail/com.tencent.mm", False),
    ("某品牌应用市场", "https://appgallery.huawei.com/", False),
]


def probe(label, url, referer):
    hdrs = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    if referer:
        hdrs["Referer"] = "https://tousu.sina.com.cn/"
        hdrs["Accept"] = "application/json, text/plain, */*"
        hdrs["X-Requested-With"] = "XMLHttpRequest"
    try:
        r = requests.get(url, headers=hdrs, timeout=25, allow_redirects=True)
    except Exception as e:  # noqa: BLE001
        return {"label": label, "ok": False, "err": type(e).__name__ + ": " + str(e)[:120]}
    body = r.text or ""
    low = body.lower()
    looks_json = low.lstrip()[:1] in ("{", "[")
    snippet = body[:180].replace("\n", " ")
    if looks_json:
        try:
            j = json.loads(body)
            snippet = "JSON keys=" + str(list(j.keys()) if isinstance(j, dict) else type(j))[:120]
        except Exception:  # noqa: BLE001
            pass
    return {
        "label": label,
        "ok": r.status_code == 200 and len(body) > 200,
        "status": r.status_code,
        "len": len(body),
        "ctype": (r.headers.get("content-type") or "")[:40],
        "json": looks_json,
        "snippet": snippet,
        "url_final": r.url[:120],
    }


if __name__ == "__main__":
    out = []
    for label, url, ref in TARGETS:
        res = probe(label, url, ref)
        out.append(res)
        print(json.dumps(res, ensure_ascii=False))
    Path = None
    import pathlib
    pathlib.Path(__file__).resolve().parent.parent.joinpath(
        "results", "probe_sources.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
