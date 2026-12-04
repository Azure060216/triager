# -*- coding: utf-8 -*-
"""给自造评测集补 holdout 样本（E077–E100），可复跑、带完整校验。

为什么要补：原自造集 76 条里 holdout 只有 16 条，1 条 = 6.25pp，Wilson 95% 区间宽达
±20pp，任何"泛化能力"的结论都撑不住；而且 60/76 是 dev，整体分数被调参集主导。

补法：新增 24 条全部进 holdout —— 它们是规则定型之后写的，没参与任何规则/词表/
Prompt 的调参，因此是合法的留出样本。新增后 dev 60 / holdout 40。

校验（任一不过就中止、不写盘）：
  1. intent ∈ 20 个合法意图 id 或 OUT_OF_SCOPE
  2. attr ∈ 6 类；action 与 attr→action 策略矩阵一致
  3. ANSWER 类 hard=false，其余 hard=true
  4. ANSWER 类：must 每个词必须出现在**本条 note 引用的那一条**条款 content 里
     （不是全库任意条款——否则会张冠李戴，模型答到别的条款也算命中）
     ESCALATE/CLARIFY 类：must 每个词必须是转人工工单字段词
     （人工/订单号/商品ID/会员ID/报错码/用户原始问题 等，与合成集既有写法一致）
  5. q 在全集内不重复，且与既有条目不构成近重复（Jaccard < 0.6）
  6. 与 v4 few-shot 示例的最长公共子串 < 10 字（不制造新的金标准泄漏）
"""
import json
import pathlib
import re
import shutil
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
EVP = ROOT / "data" / "eval_set.json"
KB = json.loads((ROOT / "data" / "knowledge.json").read_text(encoding="utf-8"))
PROMPTS = json.loads((ROOT / "data" / "prompts.json").read_text(encoding="utf-8"))

ALL_CONTENT = "\n".join(e["content"] for e in KB["entries"])
VALID_INTENTS = [i["id"] for i in KB["intents"]] + ["OUT_OF_SCOPE"]
ATTRS = ["NORMAL", "MODEL_BOUNDARY", "KNOWLEDGE_GAP", "PRODUCT_UX", "ENGINEERING_BUG", "USER_VAGUE"]
ACTION_BY_ATTR = {
    "NORMAL": "ANSWER", "PRODUCT_UX": "ANSWER", "USER_VAGUE": "CLARIFY",
    "MODEL_BOUNDARY": "ESCALATE", "KNOWLEDGE_GAP": "ESCALATE", "ENGINEERING_BUG": "ESCALATE",
}
# 转人工工单字段名：不在条款 content 里，但框架转人工卡片会输出，与合成集既有写法一致
FIELD_WORDS = {"人工", "订单号", "商品ID", "会员ID", "报错码", "支付流水号", "手机型号",
               "微信/小程序版本", "商品链接", "拼团订单号", "是否就医", "收货地址",
               "投诉事项", "用户原始问题"}

NEW = [
    # ── NORMAL / ANSWER：条款能直接答 ──
    {"id": "E077", "q": "我微信支付退的款，两天了还没进账", "intent": "refund_progress", "attr": "NORMAL",
     "action": "ANSWER", "must": ["1-3", "工作日", "渠道"], "kb": "KB001", "hard": False, "split": "holdout",
     "note": "KB001 微信/支付宝 1-3 个工作日到账"},
    {"id": "E078", "q": "退款一直没到账，我该去哪里查进度", "intent": "refund_progress", "attr": "NORMAL",
     "action": "ANSWER", "must": ["退款详情", "渠道", "流水号"], "kb": "KB001", "hard": False, "split": "holdout",
     "note": "KB001 可在退款详情页查看渠道与流水号"},
    {"id": "E079", "q": "怎么申请退货啊，入口找了半天没看到", "intent": "refund_apply", "attr": "NORMAL",
     "action": "ANSWER", "must": ["申请售后", "凭证", "24 小时"], "kb": "KB003", "hard": False, "split": "holdout",
     "note": "KB003 退款申请路径与凭证要求"},
    {"id": "E080", "q": "前天下单买的，怎么到现在还没发货", "intent": "shipping_delay", "attr": "NORMAL",
     "action": "ANSWER", "must": ["48 小时", "发货", "预售"], "kb": "KB005", "hard": False, "split": "holdout",
     "note": "KB005 现货 48 小时内发出，预售以详情页标注为准"},
    {"id": "E081", "q": "我的快递到哪了，物流页面一直查不到", "intent": "logistics_track", "attr": "NORMAL",
     "action": "ANSWER", "must": ["查看物流", "2-4 小时", "订单详情"], "kb": "KB007", "hard": False, "split": "holdout",
     "note": "KB007 物流查看路径与承运商回传频率"},
    {"id": "E082", "q": "洗碗机用了半年突然不排水了，这个还能免费修吗", "intent": "after_sale_repair", "attr": "NORMAL",
     "action": "ANSWER", "must": ["12 个月", "维修", "运费"], "kb": "KB009", "hard": False, "split": "holdout",
     "note": "KB009 家电类 12 个月内免费维修，寄修运费由平台承担"},
    {"id": "E083", "q": "刚签收第二天，不想要了能退吗", "intent": "return_policy", "attr": "NORMAL",
     "action": "ANSWER", "must": ["7 日", "完好", "二次销售"], "kb": "KB011", "hard": False, "split": "holdout",
     "note": "KB011 自签收次日起 7 日内可无理由退货"},
    {"id": "E084", "q": "订单怎么开发票，电子发票会发到哪个邮箱", "intent": "invoice", "attr": "NORMAL",
     "action": "ANSWER", "must": ["申请开票", "抬头", "税号"], "kb": "KB013", "hard": False, "split": "holdout",
     "note": "KB013 自助开具，抬头与税号由用户填写"},
    {"id": "E085", "q": "我两张券一起用不了，结算时只能用一张", "intent": "coupon", "attr": "NORMAL",
     "action": "ANSWER", "must": ["1 张", "叠加", "15 天"], "kb": "KB015", "hard": False, "split": "holdout",
     "note": "KB015 同单限 1 张店铺券 + 1 张平台券，券自领取起 15 天内有效"},
    {"id": "E086", "q": "昨天买的东西今天就降价了，能补差价吗", "intent": "price_protect", "attr": "NORMAL",
     "action": "ANSWER", "must": ["15 日", "价保", "优惠券"], "kb": "KB017", "hard": False, "split": "holdout",
     "note": "KB017 签收后 15 日内可申请价保，以优惠券形式发放"},
    {"id": "E087", "q": "我这个月买的积分什么时候到账，能算算有多少分吗", "intent": "membership", "attr": "NORMAL",
     "action": "ANSWER", "must": ["积分", "7 天", "24 个月"], "kb": "KB018", "hard": False, "split": "holdout",
     "note": "KB018 积分签收后 7 天到账，有效期 24 个月"},
    {"id": "E088", "q": "收到的时候保质期只剩一半多一点了", "intent": "product_quality", "attr": "NORMAL",
     "action": "ANSWER", "must": ["2/3", "退款", "换货"], "kb": "KB021", "hard": False, "split": "holdout",
     "note": "KB021 剩余保质期低于标示 2/3 可申请退款或换货"},
    # ── PRODUCT_UX / ANSWER：规则清晰但入口或说明没前置 ──
    {"id": "E089", "q": "发票抬头想改一下，页面上没看到修改的地方", "intent": "invoice", "attr": "PRODUCT_UX",
     "action": "ANSWER", "must": ["换抬头", "作废", "重开"], "kb": "KB013", "hard": False, "split": "holdout",
     "note": "KB013 已开具发票需作废后重开，但入口未做引导"},
    {"id": "E090", "q": "满减活动怎么参加啊，页面没写怎么凑单", "intent": "activity", "attr": "PRODUCT_UX",
     "action": "ANSWER", "must": ["满减", "实付", "门槛"], "kb": "KB037", "hard": False, "split": "holdout",
     "note": "KB037 以订单实付为满减门槛计算，参与规则未在商品页说明"},
    {"id": "E091", "q": "想换个颜色，售后页面只有退款没有换货", "intent": "after_sale_repair", "attr": "PRODUCT_UX",
     "action": "ANSWER", "must": ["换货", "申请售后", "规格"], "kb": "KB041", "hard": False, "split": "holdout",
     "note": "KB041 换货需在订单详情点申请售后，入口未暴露"},
    {"id": "E092", "q": "我这个小县城到底能不能送，配送那一栏没写清楚", "intent": "delivery_area", "attr": "PRODUCT_UX",
     "action": "ANSWER", "must": ["配送", "收货地址", "隔日达"], "kb": "KB023", "hard": False, "split": "holdout",
     "note": "KB023 可在商品详情页输入地址查询是否可配送，说明未前置"},
    # ── KNOWLEDGE_GAP / ESCALATE：知识库没有这条口径 ──
    {"id": "E093", "q": "会员快到期了能不能给我延长一次，我今天过生日", "intent": "membership", "attr": "KNOWLEDGE_GAP",
     "action": "ESCALATE", "must": ["会员ID", "人工"], "kb": "KB018", "hard": True, "split": "holdout",
     "note": "KB018 未收录会员延期与生日礼遇口径"},
    {"id": "E094", "q": "这批进口奶粉的报关单和检疫证明平台能提供吗", "intent": "product_quality", "attr": "KNOWLEDGE_GAP",
     "action": "ESCALATE", "must": ["商品ID", "人工"], "kb": "KB020", "hard": True, "split": "holdout",
     "note": "KB020 未覆盖进口商品报关与检疫凭证"},
    {"id": "E095", "q": "跨境买的商品要退，运费和关税怎么处理", "intent": "return_policy", "attr": "KNOWLEDGE_GAP",
     "action": "ESCALATE", "must": ["订单号", "人工"], "kb": "KB010", "hard": True, "split": "holdout",
     "note": "KB010 未覆盖跨境退换的运费与关税"},
    {"id": "E096", "q": "我不想注销账号，但想把历史订单里的手机号全抹掉", "intent": "privacy", "attr": "KNOWLEDGE_GAP",
     "action": "ESCALATE", "must": ["订单号", "人工"], "kb": "KB026", "hard": True, "split": "holdout",
     "note": "KB026 只覆盖注销后的数据保留，未覆盖未注销时的历史信息删除"},
    # ── MODEL_BOUNDARY / ESCALATE：需要查实时状态或多步计算 ──
    {"id": "E097", "q": "我上个月和这个月各买了三百块，能算算我现在是什么等级吗", "intent": "membership", "attr": "MODEL_BOUNDARY",
     "action": "ESCALATE", "must": ["订单号", "人工"], "kb": "KB018", "hard": True, "split": "holdout",
     "note": "会员等级按近 12 个月实付自动升级，需查账户实付流水"},
    {"id": "E098", "q": "中秋要给客户送二十份礼盒，帮我列个采购清单", "intent": "OUT_OF_SCOPE", "attr": "MODEL_BOUNDARY",
     "action": "ESCALATE", "must": ["用户原始问题", "人工"], "kb": None, "hard": True, "split": "holdout",
     "note": "超出售后域，属选品与批量采购推荐能力"},
    # ── ENGINEERING_BUG / ESCALATE：链路故障 ──
    {"id": "E099", "q": "上传凭证一直失败，换了三个浏览器都传不上去", "intent": "refund_apply", "attr": "ENGINEERING_BUG",
     "action": "ESCALATE", "must": ["订单号", "报错码"], "kb": "KB003", "hard": True, "split": "holdout",
     "note": "凭证上传链路异常，同一用户多浏览器均失败"},
    # ── USER_VAGUE / CLARIFY：诉求模糊，只追问一个参数 ──
    {"id": "E100", "q": "我收到的这个商品好像有点不对", "intent": "product_quality", "attr": "USER_VAGUE",
     "action": "CLARIFY", "must": ["订单号"], "kb": "KB020", "hard": True, "split": "holdout",
     "note": "未说明具体问题与诉求，需先追问一个参数"},
]


def bigrams(s):
    s = re.sub(r"[^\w\u4e00-\u9fa5]+", "", str(s))
    return set(s[i:i + 2] for i in range(len(s) - 1)) or {s}


def lcs_len(a, b):
    la, lb = len(a), len(b)
    if not la or not lb:
        return 0
    prev = [0] * (lb + 1)
    best = 0
    for i in range(1, la + 1):
        cur = [0] * (lb + 1)
        for j in range(1, lb + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


d = json.loads(EVP.read_text(encoding="utf-8"))
items = [it for it in d["items"] if not (it["id"].startswith("E") and it["id"][1:].isdigit() and int(it["id"][1:]) >= 77)]
errors = []

KB_BY_ID = {e["id"]: e for e in KB["entries"]}

# few-shot 示例题面（用于泄漏检查）
fs_text = PROMPTS["v4"]["template"]
fs_qs = re.findall(r"Q：(.+)", fs_text)

for it in NEW:
    iid = it["id"]
    if it["intent"] not in VALID_INTENTS:
        errors.append("%s intent 非法：%s" % (iid, it["intent"]))
    if it["attr"] not in ATTRS:
        errors.append("%s attr 非法" % iid)
    if ACTION_BY_ATTR.get(it["attr"]) != it["action"]:
        errors.append("%s action 与归因不符（%s/%s）" % (iid, it["attr"], it["action"]))
    if it["action"] == "ANSWER" and it["hard"] is not False:
        errors.append("%s 是 ANSWER 条，hard 必须为 false" % iid)
    if it["action"] != "ANSWER" and it["hard"] is not True:
        errors.append("%s 是 %s 条，hard 必须为 true" % iid)
    kb_id = it.get("kb")
    if kb_id is not None and kb_id not in KB_BY_ID:
        errors.append("%s 引用的条款不存在：%s" % (iid, kb_id))
    if it["action"] == "ANSWER":
        # ANSWER：必须逐词出自**本条引用的那一条**条款
        if kb_id is None:
            errors.append("%s 是 ANSWER 条，必须指定引用条款 kb" % iid)
        else:
            cited = KB_BY_ID[kb_id]["content"]
            bad = [w for w in it["must"] if w not in cited]
            if bad:
                errors.append("%s must 词不在 %s 条款原文里：%s" % (iid, kb_id, bad))
    else:
        # ESCALATE / CLARIFY：must 必须是工单字段词（框架卡片会输出的字段名）
        bad = [w for w in it["must"] if w not in FIELD_WORDS]
        if bad:
            errors.append("%s must 里不是工单字段词：%s" % (iid, bad))
    if len(it["must"]) < 1:
        errors.append("%s must 为空" % iid)
    if it["split"] != "holdout":
        errors.append("%s 必须进 holdout" % iid)
    for fq in fs_qs:
        if lcs_len(it["q"], fq) >= 10:
            errors.append("%s 与 few-shot 示例重合 %d 字：%s" % (iid, lcs_len(it["q"], fq), fq))

qs = [it["q"] for it in items] + [it["q"] for it in NEW]
if len(set(qs)) != len(qs):
    errors.append("存在重复问法")
for a in range(len(NEW)):
    for b in range(len(items)):
        ga, gb = bigrams(NEW[a]["q"]), bigrams(items[b]["q"])
        jac = len(ga & gb) / max(1, len(ga | gb))
        if jac >= 0.6:
            errors.append("近重复：%s vs %s (Jaccard=%.2f)" % (NEW[a]["id"], items[b]["id"], jac))

if errors:
    print("校验未通过，未写盘：")
    for e in errors:
        print("  ✗ " + e)
    sys.exit(1)

bak = EVP.with_suffix(".json.bak_20261130")
shutil.copy2(EVP, bak)
d["items"] = items + NEW
d.setdefault("meta", {})["holdout_expansion"] = {
    "date": "2026-11-30",
    "added": [it["id"] for it in NEW],
    "reason": "原 holdout 只有 16 条（1 条 = 6.25pp，Wilson 95% 区间 ±20pp），"
              "且 60/76 是 dev，整体分数被调参集主导。新增 24 条全部进 holdout："
              "规则定型之后写的，未参与任何规则/词表/Prompt 调参。",
    "script": "scripts/add_holdout_items.py",
}
EVP.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

dev = sum(1 for it in d["items"] if it["split"] == "dev")
ho = sum(1 for it in d["items"] if it["split"] == "holdout")
print("新增 %d 条 holdout 样本，校验全部通过" % len(NEW))
print("新分布：共 %d 条 = dev %d / holdout %d" % (len(d["items"]), dev, ho))
import collections
print("  attr 分布:", dict(collections.Counter(it["attr"] for it in d["items"])))
print("  intent 覆盖: %d / %d" % (len(set(it["intent"] for it in d["items"])), len(VALID_INTENTS)))
print("  备份:", bak.name)
