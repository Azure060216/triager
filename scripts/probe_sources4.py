# -*- coding: utf-8 -*-
"""落盘一份黑猫详情页 HTML 并定位正文所在结构。"""
import pathlib
import re
import sys

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

import requests  # noqa: E402

H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"}
U = "[原始链接已移除]"
h = requests.get(U, headers=H, timeout=30).text
p = pathlib.Path(__file__).resolve().parent.parent / "results" / "_tmp_blackcat_detail.html"
p.write_text(h, encoding="utf-8")
print("saved", len(h), "->", p.name)

for kw in ["complainContent", "complain_content", "ts-b-content", "投诉内容", "处理状态",
           "商家", "orderContent", "contentText", "相关投诉", "同类", "我要投诉",
           "complaint/view", "keyword", "category", "ts-b-", "data-id"]:
    print("%-18s @ %s" % (kw, h.find(kw)))

# 打印投诉正文附近的一小段
i = h.find("ts-b-content")
if i > 0:
    print("---- around ts-b-content ----")
    print(re.sub(r"\s+", " ", h[i - 300:i + 1500]))
