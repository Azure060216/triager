# -*- coding: utf-8 -*-
"""B-2：从黑猫投诉 sitemap 抓取真实用户投诉语料，抽取结构化字段并按品类分类。

为什么需要它
------------
真实语料评测集目前 68 条全部来自黑猫投诉，且 64.7% 是 product_quality（生鲜/食品质量），
品类偏斜严重（README §6 局限之一）。黑猫的 /sitemap/ 是一个约 3.3MB 的完整投诉 URL 池
（远多于已用的 68 条），本脚本从池子里再抽一批，并按品类筛出非生鲜条目。

做法
----
1) 读 https://tousu.sina.com.cn/sitemap/ → 正则取全部 complaint/view URL
2) 跳过已在 data/raw_corpus.jsonl 里的编号
3) 逐条抓详情页，抽：投诉编号/投诉对象/投诉问题/投诉要求/涉诉金额/投诉进度/发起时间/正文
4) 按关键词把正文归到品类（生鲜食品 / 数码 / 家电 / 宠物 / 日百 / 服饰美妆 / 其他）

用法：python scripts/crawl_blackcat.py --limit 400 --out data/raw_corpus_v2.jsonl
"""
import argparse
import json
import pathlib
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

import requests  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
SITEMAP = "https://tousu.sina.com.cn/sitemap/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")
H = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}

# 品类关键词表（命中即归类，按顺序优先；先判细分品类，避免"食品"把家电吃掉）
CATEGORY_RULES = [
    ("宠物", ["猫粮", "狗粮", "猫砂", "宠物", "狗子", "猫咪", "狗狗", "铲屎官", "驱虫", "宠物医院"]),
    ("家电", ["空调", "冰箱", "洗衣机", "电视", "热水器", "油烟机", "洗碗机", "电饭煲", "微波炉",
              "电磁炉", "电吹风", "剃须刀", "破壁机", "净水器", "家用电器", "家电"]),
    ("数码", ["手机", "电脑", "笔记本电脑", "平板", "耳机", "相机", "智能手表", "手环", "充电器",
              "充电线", "数据线", "移动电源", "键盘", "鼠标", "显示器", "无人机", "智能音箱",
              "充电宝", "充电", "数码"]),
    ("日百", ["纸巾", "洗衣液", "牙膏", "沐浴露", "洗发水", "卫生巾", "纸尿裤", "洗发", "沐浴",
              "洁厕", "洗洁精", "抽纸", "卷纸", "垃圾袋", "保鲜膜"]),
    ("服饰美妆", ["衣服", "外套", "裤子", "鞋", "球鞋", "服装", "尺码", "连衣裙", "羽绒服",
                  "面膜", "口红", "化妆品", "护肤", "洗发水套装"]),
    ("生鲜食品", ["水果", "生鲜", "蔬菜", "猪肉", "牛肉", "羊肉", "鸡蛋", "鸭蛋", "牛奶", "酸奶",
                  "奶粉", "零食", "食品", "保质期", "发霉", "变质", "食品安全", "大米", "食用油",
                  "调味", "烘焙", "面包", "蛋糕", "雪糕", "冰淇淋", "饮料", "酒", "特产", "蜜瓜",
                  "水果店", "菜场", "生鲜店", "海鲜", "冷冻", "冷链", "虫", "虾", "蟹", "鱼", "鸭",
                  "鸡", "肉", "菜", "果", "粥", "汤", "果切"]),
]
CAT_ORDER = ["生鲜食品", "数码", "家电", "宠物", "日百", "服饰美妆"]


def strip_tags(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def field(html, label):
    """取 <li><label>标签</label> ... </li> 里的纯文本。"""
    m = re.search(r"<label>%s</label>(.*?)</li>" % re.escape(label), html, re.S)
    return strip_tags(m.group(1)) if m else ""


def extract(html):
    cid = field(html, "投诉编号")
    if not cid:
        return None
    m = re.search(r'class="c_link"[^>]*>([^<]+)</a>', html)
    merchant = (m.group(1).strip() if m else field(html, "投诉对象"))
    tags = field(html, "投诉问题")
    demand = field(html, "投诉要求")
    amount = field(html, "涉诉金额")
    m = re.search(r"<label>投诉进度</label>\s*<b>(.*?)</b>", html, re.S)
    progress = strip_tags(m.group(1)) if m else ""
    m = re.search(r'<span class="u-date">([^<]+)</span>', html)
    date = (m.group(1).strip() if m else "")
    # 正文：发起投诉的人写的第一段（商家回复在后面的 ts-reply 里）
    i = html.find("于黑猫投诉平台发起")
    text = ""
    if i > 0:
        m = re.search(r"<p>([^<>]{12,})</p>", html[i:i + 12000])
        if m:
            text = m.group(1).strip()
    if not text:
        return None
    return {
        "id": "R" + cid,
        "cid": cid,
        "text": text,
        "merchant": merchant,
        "tags": tags,
        "demand": demand,
        "amount": amount,
        "progress": progress,
        "date": date,
        "source": "黑猫投诉 tousu.sina.com.cn",
        "url": "",
    }


def categorize(row):
    hay = " ".join([row["text"], row["merchant"], row["tags"]])
    for name, kws in CATEGORY_RULES:
        for kw in kws:
            if kw in hay:
                row["category"] = name
                row["category_kw"] = kw
                return row
    row["category"] = "其他"
    row["category_kw"] = ""
    return row


def fetch(url):
    try:
        r = requests.get(url, headers=H, timeout=25)
        if r.status_code != 200:
            return None
        return extract(r.text or "")
    except Exception:  # noqa: BLE001
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=400, help="最多抓多少条新投诉")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default="data/raw_corpus_v2.jsonl")
    args = ap.parse_args()

    print("读 sitemap…", flush=True)
    sm = requests.get(SITEMAP, headers=H, timeout=90).text or ""
    urls = re.findall(r"[原始链接已移除]", sm)
    print("sitemap 内投诉 URL：%d 条" % len(urls), flush=True)

    seen_path = ROOT / "data" / "raw_corpus.jsonl"
    used = set()
    if seen_path.exists():
        for line in seen_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                used.add(json.loads(line)["id"])

    todo = [(cid, sld) for cid, sld in urls if ("R" + cid) not in used]
    print("排除已用 %d 条后剩余 %d 条，本次取前 %d 条" % (len(used), len(todo), args.limit), flush=True)
    todo = todo[:args.limit]

    out_path = ROOT / args.out
    rows, done, t0 = [], 0, time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for row in ex.map(lambda t: fetch("[原始链接已移除]" % t), todo):
            done += 1
            if row:
                rows.append(categorize(row))
            if done % 50 == 0:
                print("  已抓 %d/%d，有效 %d，用时 %.0fs" % (done, len(todo), len(rows), time.time() - t0), flush=True)

    with out_path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    import collections
    print("写入 %s：%d 条" % (out_path.name, len(rows)), flush=True)
    print("品类分布：", dict(collections.Counter(r["category"] for r in rows)), flush=True)
    print("意图候选线索（投诉问题标签 Top15）：", flush=True)
    for t, c in collections.Counter(
            x for r in rows for x in r["tags"].split(",") if x).most_common(15):
        print("   %-24s %d" % (t, c), flush=True)


if __name__ == "__main__":
    main()
