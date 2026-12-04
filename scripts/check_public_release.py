# -*- coding: utf-8 -*-
"""发布前自检：确认仓库里没有会被公开后追回真实用户 / 真实商家的东西。

为什么要有这个脚本
------------------
「上传 GitHub」和「上传一个 Demo」不是一回事。本项目的评测集里有真实用户投诉语料，
一旦公开发布就不可撤回（会被爬、被缓存、被搜索引擎收录）。所以发布前必须机械地核一遍，
而不是靠眼睛扫一眼。

检查项
------
1. 真实投诉编号：黑猫投诉的编号本身是可回查向量（能定位到原始投诉页）
2. 带 sld 签名的原始投诉 URL
3. 正文里的真实电商平台 / 商家 / 公司 / 品牌名
4. 个人可识别信息：手机号、身份证号、长数字订单号、含门牌号的地址
5. 密钥：.env 文件、sk- 开头的 key
6. 未脱敏的中间文件：原始语料 raw_corpus*.jsonl、本地回滚备份 *.bak_*
7. 浏览器临时目录（_edge_tmp_*）与 __pycache__
8. 仓库体积（GitHub 单文件 100MB 硬限制）

用法：
    python scripts/check_public_release.py
退出码 0 = 全部通过；1 = 有必须处理的问题。
"""
import json
import pathlib
import re
import sys
from collections import Counter

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent

# 真实投诉编号（短编号 R0001 这类是早期自造的假编号）
REAL_ID_RE = re.compile(r"R\d{6,}")
SIGNED_URL_RE = re.compile(r"https?://[^\s\"']*sld=[^\s\"']*")
# 注意：前后不能紧邻数字或小数点，否则会把 "71.66666666666667" 这类
# 百分比浮点数的尾数误判成订单号。
PHONE_RE = re.compile(r"(?<![\d.])1[3-9]\d{9}(?![\d.])")
IDCARD_RE = re.compile(r"(?<![\d.])\d{17}[\dXx](?![\d.])")
ORDER_RE = re.compile(r"(?<![\d.])\d{12,}(?![\d.])")
ADDR_RE = re.compile(r"[省市区县镇村路街道号]{2,}\d+[号栋幢单元室]")
KEY_RE = re.compile(r"sk-[A-Za-z0-9]{16,}")

# 真实平台 / 商家 / 品牌 / 机型名（与 make_public_release.py 的映射表一致）
#
# ⚠️ 例外：「支付宝」不在检查列表里 —— 它是知识库条款里的**支付渠道**表述
# （KB001「微信/支付宝 1-3 个工作日」），不指向任何被投诉的商家，
# 保留它是为了条款表述准确；把它换掉反而会改坏 must 要点词。
REAL_NAMES = [
    "淘宝", "天猫", "京东", "拼多多", "唯品会", "微店", "闲鱼", "快手", "快团团", "抖音",
    "小红书", "央视频", "易健付", "叮咚买菜", "货拉拉", "网易云音乐", "咪咕",
    "爱回收", "苹果", "华为", "小米", "李宁", "百丽", "巴拉巴拉", "霸王茶姬",
    "京东客服", "阿里客服", "美团客服小美", "拼多多客户服务",
]

# 已知虚构 token：自造评测集里仿真实平台格式的**虚构**订单号
ALLOW_TOKENS = ["20260812003871"]

# 脱敏脚本自身按设计包含完整替换表，检查时要跳过
SKIP_FILES = {"make_public_release.py", "check_public_release.py"}

TEXT_SUFFIXES = {".json", ".md", ".py", ".js", ".html", ".css", ".txt", ".jsonl", ".yml", ".yaml"}
SKIP_DIRS = {"__pycache__", ".git", "node_modules"}


def iter_text_files():
    for p in sorted(ROOT.rglob("*")):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.name.startswith("_edge_tmp"):
            continue
        if p.suffix.lower() not in TEXT_SUFFIXES:
            continue
        yield p


def main():
    problems = []
    warnings = []
    stats = Counter()

    for p in iter_text_files():
        rel = p.relative_to(ROOT)
        if p.name in SKIP_FILES:
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            continue
        for tok in ALLOW_TOKENS:
            txt = txt.replace(tok, "")
        if REAL_ID_RE.search(txt):
            problems.append("真实投诉编号残留：%s" % rel)
        if SIGNED_URL_RE.search(txt):
            problems.append("带签名的原始投诉 URL：%s" % rel)
        for name in REAL_NAMES:
            if name in txt:
                problems.append("真实平台/商家名「%s」：%s" % (name, rel))
                break
        for label, rx in [("手机号", PHONE_RE), ("身份证", IDCARD_RE),
                          ("长数字订单号", ORDER_RE), ("含门牌号地址", ADDR_RE)]:
            if rx.search(txt):
                warnings.append("疑似%s：%s" % (label, rel))
        if KEY_RE.search(txt):
            problems.append("疑似 API Key：%s" % rel)
        if p.name == ".env" or p.suffix == ".env":
            problems.append("密钥文件入库：%s" % rel)

    # 未脱敏的中间文件
    for p in sorted((ROOT / "data").glob("raw_corpus*.jsonl")):
        problems.append("未脱敏原始语料：%s" % p.relative_to(ROOT))
    for p in sorted((ROOT / "data").glob("*.bak_*")):
        problems.append("本地回滚备份：%s" % p.relative_to(ROOT))
    for p in ROOT.iterdir():
        if p.is_dir() and p.name.startswith("_edge_tmp"):
            problems.append("浏览器临时目录：%s" % p.name)
    for p in ROOT.rglob("__pycache__"):
        if p.is_dir():
            problems.append("Python 缓存目录：%s" % p.relative_to(ROOT))

    # 体积
    total = sum(f.stat().st_size for f in ROOT.rglob("*") if f.is_file())
    biggest = sorted(((f.stat().st_size, f.relative_to(ROOT)) for f in ROOT.rglob("*")
                       if f.is_file()), reverse=True)[:3]
    for size, rel in biggest:
        if size > 100 * 1024 * 1024:
            problems.append("单文件超过 GitHub 100MB 限制：%s（%.1f MB）" % (rel, size / 1024 / 1024))

    print("=" * 68)
    print("发布前自检：%s" % ROOT)
    print("仓库体积：%.1f MB" % (total / 1024 / 1024))
    for size, rel in biggest:
        print("   最大文件：%-56s %6.1f MB" % (str(rel), size / 1024 / 1024))
    print("=" * 68)

    if problems:
        print("\n❌ 必须处理 %d 项：" % len(problems))
        for x in problems:
            print("   - " + x)
    else:
        print("\n✅ 硬性检查全部通过：")
        print("   · 0 处真实投诉编号")
        print("   · 0 处带签名的原始投诉 URL")
        print("   · 0 处真实平台 / 商家 / 品牌名")
        print("   · 0 处 API Key、无 .env")
        print("   · 无未脱敏原始语料、无本地回滚备份、无浏览器临时目录")

    if warnings:
        print("\n⚠️ 需人工确认 %d 项（可能是正常的业务数字，不一定是个人信息）：" % len(warnings))
        for x in warnings[:20]:
            print("   - " + x)
        if len(warnings) > 20:
            print("   … 另有 %d 项" % (len(warnings) - 20))

    # 真实集当前分布（顺带打印，方便核对材料口径）
    ev = ROOT / "data" / "eval_set_real.json"
    if ev.exists():
        items = json.loads(ev.read_text(encoding="utf-8")).get("items", [])
        print("\n真实集当前口径：%d 条 | attr %s" % (
            len(items), dict(Counter(i["attr"] for i in items))))
        print("             action %s | split %s" % (
            dict(Counter(i["action"] for i in items)), dict(Counter(i["split"] for i in items))))

    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
