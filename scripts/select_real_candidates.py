# -*- coding: utf-8 -*-
"""从抓回来的原始语料里筛出「电商实物商品交易」域的候选条目，交给标注脚本打金标准。

为什么要筛
----------
黑猫是全网投诉平台，语料里混了大量**非电商实物商品**的投诉：外卖骑手申诉、网约车纠纷、
运营商话费/流量、银行贷款、房租押金、直播打赏、加油站etc。这些条目的正确答案
几乎全是 MODEL_BOUNDARY / KNOWLEDGE_GAP，混进评测集只会增加噪声、稀释信号。

筛选规则（全部可复跑、可解释）
  1) 域排除：命中「非电商实物商品」黑名单词 → 丢弃
  2) 长度：正文 15~220 字，太短信息不足、太长噪声多
  3) 领域正例：必须命中「购买/订单/退款/物流/售后…���或商家本身是电商平台
  4) 抓取噪声清洗：正文里混进的「投诉问题/投诉要求/黑猫消费者服务平台」等元数据切掉
  5) 去近重复：与已有 68 条真实集、以及候选集内部，双字 Jaccard < 0.6
  6) 去重：正文完全相同只留一条
  7) 均衡：单品类、单商家设上限，避免某一类把候选池占满

用法：python scripts/select_real_candidates.py --out data/eval_set_real_new_candidates.json
"""
import argparse
import json
import pathlib
import re
import sys
from collections import Counter, defaultdict

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent

# ① 非电商实物商品域黑名单
OFF_DOMAIN = [
    "骑手", "外卖员", "配送员", "跑单", "服务分", "众包", "司机", "乘客", "网约车",
    "话费", "流量", "宽带", "套餐", "联通", "中国移动", "电信", "停机", "欠费",
    "网贷", "贷款", "借款", "还款", "逾期", "征信", "理财", "基金", "股票", "彩票",
    "房租", "押金", "租房", "房屋", "中介", "物业", "物业费",
    "医院", "挂号", "看病", "疫苗", "医美", "就医",
    "学费", "考研", "驾校", "培训", "报班", "录取", "学校",
    "招聘", "面试", "离职", "加班", "社保", "公积金", "工资",
    "直播", "主播", "打赏", "礼物", "游戏充值", "点券", "皮肤", "抽卡",
    "加油站", "停车", "洗车", "加油", "充电桩", "共享单车",
    "快递员", "驿站", "理赔", "保险", "宠物医院", "婚庆",
    "游戏", "短视频", "小说", "小说阅读",
    # 实物商品之外的交易形态：二手车 / 金融支付 / 本地生活服务
    "摩托车", "二手车", "车行", "4S店", "轮胎", "车辆过户", "POS", "刷卡", "支付机构",
    "干洗", "洗衣店", "家政", "保洁", "装修", "搬家", "宠物寄养", "摄影", "打印",
    # 交通票务与虚拟商品：不是实物商品订单
    "火车票", "改签", "高铁", "机票", "航班", "车票", "虚拟充值", "微信豆", "Q币",
    "点卡", "游戏币", "皮肤", "话费充值",
]
# ①b 外卖/出行/共享充电等「非购物订单」的骑手侧与计价纠纷
#     这些条目正文里常不出现"骑手"二字（写的是"我给顾客送餐""接了秒送单子"），
#     所以必须同时按「商家名」和「事件词」两道筛。
OFF_MERCHANT = ["外卖", "秒送", "出行", "打车", "充电宝", "共享充电", "优拜", "哈啰", "青桔", "跑腿"]
OFF_EVENT = [
    "送餐", "餐损", "接单", "跑单", "送到了顾客", "顾客不开门", "超时扣款", "申诉无门",
    "扣了餐", "配送费才", "平台判责", "骑手", "高速费", "加收", "乱收费",
    # 即时零售餐饮类：闪购/美团上的"订单"是餐，不是可七天无理由的实物商品订单
    "出餐", "餐品", "菜品", "咖啡", "奶茶", "快餐", "外卖柜", "充电宝", "快驴",
    "私活", "抢单", "强尾派", "乱派", "电动车", "配送员", "误触到了流量",
    "抽检", "装备抽检", "顾客自己取消", "配送费", "餐费",
]
# ② 电商实物商品域正例词
IN_DOMAIN = [
    "订单", "商家", "客服", "退款", "退货", "商品", "发货", "物流", "收到", "购买",
    "下单", "平台", "快递", "发票", "优惠券", "会员", "价保", "售后", "换货", "收货",
    "包裹", "签收", "退货退款", "运费险", "购物", "商城", "旗舰店", "专卖店",
]
PLATFORM_MERCHANTS = [
    "云栖优选", "云栖优选", "云栖优选", "云栖优选", "云栖优选", "苏宁", "云栖优选", "云栖优选", "得物",
    "某手机品牌", "某品牌", "某品牌", "某品牌", "优衣库", "安踏", "耐克", "阿迪", "森马", "太平鸟",
    "优品", "旗舰店", "官方", "客服", "商城", "美团", "闪购", "某二手交易平台", "某内容社区",
]
# ③ 抓取噪声：正文里混进来的页面元数据
NOISE_MARKERS = [
    "投诉问题\n", "投诉要求\n", "涉诉金额\n", "黑猫消费者服务平台", "自动完成",
    "投诉编号\n", "投诉进度\n",
]

CAT_CAP = 40      # 单品类最多候选数
MERCHANT_CAP = 10  # 单商家最多候选数
LEN_MIN, LEN_MAX = 15, 220


def bigrams(s):
    s = re.sub(r"[^\w\u4e00-\u9fa5]+", "", s)
    return set(s[i:i + 2] for i in range(len(s) - 1)) or {s}


def clean(text):
    t = text or ""
    for m in NOISE_MARKERS:
        i = t.find(m)
        if i > 0:
            t = t[:i]
    t = re.sub(r"\s+", " ", t).strip()
    # 去掉结尾常见的「依据《中华人民共和国…」」等不影响理解的长尾巴（保留前 200 字）
    return t[:LEN_MAX]


def in_domain(row):
    hay = row["text"] + " " + row["merchant"]
    if any(w in hay for w in OFF_DOMAIN):
        return False, "非电商实物商品域"
    if any(w in row["merchant"] for w in OFF_MERCHANT):
        return False, "商家属外卖/出行/共享充电"
    if any(w in row["text"] for w in OFF_EVENT):
        return False, "骑手侧/计价纠纷"
    if any(w in hay for w in IN_DOMAIN):
        return True, ""
    if any(w in row["merchant"] for w in PLATFORM_MERCHANTS):
        return True, ""
    return False, "无电商域信号"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/eval_set_real_new_candidates.json")
    ap.add_argument("--limit", type=int, default=140)
    args = ap.parse_args()

    raw = [json.loads(l) for l in (ROOT / "data" / "raw_corpus_v2.jsonl")
           .read_text(encoding="utf-8").splitlines() if l.strip()]
    old = [json.loads(l) for l in (ROOT / "data" / "raw_corpus.jsonl")
           .read_text(encoding="utf-8").splitlines() if l.strip()]
    old_ids = {r["id"] for r in old}
    old_bg = [bigrams(r["text"]) for r in old]

    stats = Counter()
    pool = []
    for r in raw:
        if r["id"] in old_ids:
            stats["跳过：已在原语料"] += 1
            continue
        r["text"] = clean(r["text"])
        if not (LEN_MIN <= len(r["text"]) <= LEN_MAX):
            stats["跳过：长度不在 %d~%d" % (LEN_MIN, LEN_MAX)] += 1
            continue
        ok, why = in_domain(r)
        if not ok:
            stats["跳过：%s" % why] += 1
            continue
        pool.append(r)
    stats["进入候选池"] = len(pool)

    # 去近重复（与原 68 条 + 池内）
    kept, kept_bg = [], []
    for r in pool:
        g = bigrams(r["text"])
        dup = False
        for og in old_bg:
            if len(g & og) / max(1, len(g | og)) >= 0.6:
                dup = True
                break
        if not dup:
            for kg, ki in kept_bg:
                if len(g & kg) / max(1, len(g | kg)) >= 0.6:
                    dup = True
                    break
        if dup:
            stats["跳过：近重复"] += 1
            continue
        kept.append(r)
        kept_bg.append((g, r["id"]))

    # 均衡：单品类、单商家设上限
    per_cat, per_merchant = Counter(), Counter()
    final = []
    for r in kept:
        c = r["category"]
        m = r["merchant"][:8]
        if per_cat[c] >= CAT_CAP or per_merchant[m] >= MERCHANT_CAP:
            stats["跳过：品类/商家配额满"] += 1
            continue
        per_cat[c] += 1
        per_merchant[m] += 1
        final.append(r)
        if len(final) >= args.limit:
            break

    out = [{
        "id": r["id"], "text": r["text"], "merchant": r["merchant"], "tags": r["tags"],
        "demand": r["demand"], "amount": r["amount"], "progress": r["progress"],
        "date": r["date"], "category": r["category"], "url": r["url"],
    } for r in final]
    (ROOT / args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("原始 %d 条 → 候选 %d 条（写入 %s）" % (len(raw), len(out), args.out))
    for k, v in stats.most_common():
        print("   %-24s %d" % (k, v))
    print("品类分布:", dict(Counter(r["category"] for r in final)))
    print("商家 Top10:", Counter(r["merchant"][:8] for r in final).most_common(10))
    print("标签 Top20:", [t for t, _ in Counter(
        x for r in final for x in r["tags"].split(",") if x).most_common(20)])


if __name__ == "__main__":
    main()
