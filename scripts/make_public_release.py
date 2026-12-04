# -*- coding: utf-8 -*-
"""把项目做成「可公开发布」的版本：脱敏 + 瘦身 + 仓库卫生。

为什么需要这个脚本
------------------
这个项目要公开上传 GitHub。公开 = 不可撤回（会被爬、被缓存），
所以先做一次系统性的脱敏，而不是靠临场手删。

具体处理四件事：

1. **真实投诉编号重映射**
   黑猫投诉的投诉编号（如 R17403236626）本身就是一条「可回查向量」：
   拿到编号就能在公开投诉平台上定位到原始投诉原文与投诉人信息。
   108 条真实集里有 40 条用的是真实编号（其余 68 条早就是 R00xx 的假编号）。
   这里把全部真实编号重映射成 RC-001…RC-0NN，并同步改写所有引用它的文件。

2. **正文里的真实平台名 / 商家名 / 品牌名替换**
   新增的 40 条是直接从公开投诉页抓来的原文，**没有做去品牌化**——
   29/108 条里含真实电商平台、商家全称（含完整工商注册名）、品牌与机型。
   原 68 条早就按「平台名一律替换为云栖优选」的规则处理过，这次把新 40 条补齐，
   让 108 条口径一致。替换原则：**保留用户真实口语与诉求结构，只换公司/品牌/机型名**。

3. **原始语料与回滚备份移出仓库**
   data/raw_corpus*.jsonl 是未脱敏的原始抓取（含带签名的可点 URL、精确时间戳），
   data/*.bak_* 是本地回滚快照——都不该进公开仓库，但本地要留。

4. **字段级清理**
   候选/标注中间文件里的 merchant / url / _source_text / _source_url 字段直接删除。

不动的：知识库、自造评测集、Prompt、全部代码与结果指标——它们本来就与真实数据无关。

用法：
    python scripts/make_public_release.py --dry-run    # 只报告，不改
    python scripts/make_public_release.py              # 实际执行
"""
import argparse
import json
import pathlib
import re
import shutil
import sys

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
PRIVATE = ROOT.parent / "_private" / "triage_desk_pre_public"

# 真实投诉编号（长的才是真的；R0001 这类是早期自造的假编号）
REAL_ID_RE = re.compile(r"R\d{6,}")
# 采集到的带签名 URL（可点回原始投诉页）
SIGNED_URL_RE = re.compile(r"https?://[^\s\"']*sld=[^\s\"']*")

TEXT_SUFFIXES = {".json", ".md", ".py", ".js", ".html", ".css", ".txt", ".jsonl", ".yml", ".yaml"}

# ---------------------------------------------------------------------------
# 名称映射：真实公司/平台/品牌/机型 → 虚构名或泛称
# 规则：
#   · 电商平台 → 「云栖优选」（与原 68 条的口径一致，本项目本身就是虚构电商）
#   · 非电商平台 → 保留语义的泛称（某二手交易平台 / 某内容社区 / …）
#   · 产品品牌与机型 → 「某品牌」「某旗舰机型」等
#   · 具体店铺 / 公司 / 个体工商户全称 → 「某商家」「某公司」
# ---------------------------------------------------------------------------
NAME_MAP = {
    # —— 电商平台 ——
    "淘宝闪购客户关怀": "云栖优选",
    "淘宝闪购": "云栖优选",
    "淘宝": "云栖优选",
    "天猫": "云栖优选",
    "京东": "云栖优选",
    "拼多多": "云栖优选",
    "唯品会": "云栖优选",
    "微店": "云栖优选",
    "快手": "云栖优选",
    "快团团": "云栖优选",
    "抖音": "云栖优选",
    # —— 非电商平台（泛称，保留语义） ——
    "闲鱼": "某二手交易平台",
    "爱回收": "某二手回收平台",
    "小红书": "某内容社区",
    "央视频": "某视频平台",
    "易健付": "某医药平台",
    "叮咚买菜": "某生鲜平台",
    "货拉拉APP": "某货运平台",
    "网易云音乐": "某音乐平台",
    "咪咕": "某运营商",
    # —— 客服主体名 ——
    "京东金融客服": "某平台客服",
    "京东客服": "某平台客服",
    "阿里客服": "某平台客服",
    "美团客服小美": "某平台客服",
    "拼多多客户服务": "某平台客服",
    "唯品会客户服务": "某平台客服",
    "抖音电商售后官方客服": "某平台客服",
    "快手小客服": "某平台客服",
    # —— 品牌 / 机型 ——
    "华为matex5": "某折叠屏机型",
    "iPhone 18 pm": "某旗舰手机",
    "15 Pro Max": "某旗舰机型",
    "matex5": "某折叠屏机型",
    "17pro": "某手机",
    "苹果": "某品牌",
    "华为": "某品牌",
    "小米": "某手机品牌",
    "李宁": "某运动品牌",
    "百丽": "某鞋品牌",
    "町缇": "某裤装品牌",
    "五只白鹅": "某裤装品牌",
    "巴拉巴拉": "某童鞋品牌",
    "宝宝馋了": "某零食品牌",
    "霸王茶姬": "某茶饮品牌",
    "金灶电水壶": "某电水壶品牌",
    "吾岛希腊酸奶": "某酸奶品牌",
    "宏都水果生鲜店": "某生鲜店",
    "尚芒事业编": "某培训机构事业编",
    "万唯中考官方旗舰店": "某教辅旗舰店",
    "万唯中考": "某教辅品牌",
    "琦梦高端定制": "某定制店",
    "拓路者": "某户外品牌",
    "江南禧": "某水晶手串品牌",
    # —— 机构 / 公司 / 店铺全称 ——
    "莆田市荔城区迎亮定电子商务工作室（个体工商户）": "某电商商家",
    "上海纯精网络技术有限公司": "某公司",
    "广州九瑞健康管理有限公司": "某公司",
    "荆州智荣科技": "某公司",
    "临榆炸鸡腿官微": "某商家",
    "划谊辛巴特": "某商家",
    "大麦官博": "某商家",
    "游酷盛世官方": "某商家",
    "盈小花官方": "某商家",
    "睡着了就不难受": "某商家",
    "贝拉福旗舰店": "某旗舰店",
    "高墣男装旗舰店": "某男装旗舰店",
    "李宁芯享专卖店": "某专卖店",
    "蜂享家官方": "某商家",
    # —— 活动 / 权益名 ——
    "京豆": "积分",
    "东东农场": "某农场活动",
}

# 候选/标注中间文件里要整字段删掉的键（真实商家名 + 可点 URL + 原始未脱敏文本）
DROP_KEYS = {"merchant", "url", "_source_text", "_source_url", "source", "cid"}

# 替换后的叠词清理：某些原文里平台名后面本来就跟着「平台」「品牌」等词，
# 逐字替换后会留下「某二手交易平台平台」这种重复，需要收一次尾。
POST_CLEANUP = {
    "某二手交易平台平台": "某二手交易平台",
    "某电商商家某水晶手串品牌水晶手串": "某电商商家的水晶手串",
    "云栖优选电商官方客服": "云栖优选客服",
    "某运动品牌品牌": "某运动品牌",
    "某品牌某折叠屏机型": "某折叠屏机型",
    "某品牌某旗舰机型": "某旗舰机型",
    "某手机某旗舰手机": "某旗舰手机",
}


def collect_real_ids(skip):
    """扫全仓库，找出所有真实投诉编号（跳过要移出仓库的文件——它们不需要编号）。"""
    skip = set(skip)
    ids = set()
    for p in sorted(ROOT.rglob("*")):
        if not p.is_file() or "_edge_tmp" in p.parts or p in skip:
            continue
        if p.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            continue
        ids.update(REAL_ID_RE.findall(txt))
    return sorted(ids)


def build_id_map(real_ids, order):
    """编号映射：优先按评测集里的出现顺序编号，其余按字典序追加，保证可复现。"""
    m = {}
    for i, old in enumerate(order, 1):
        m[old] = "RC-%03d" % i
    nxt = len(m) + 1
    for old in real_ids:
        if old not in m:
            m[old] = "RC-%03d" % nxt
            nxt += 1
    return m


def apply_names(text):
    """按长度降序替换，避免「淘宝闪购」被「淘宝」先吃掉。"""
    for name in sorted(NAME_MAP, key=len, reverse=True):
        if name in text:
            text = text.replace(name, NAME_MAP[name])
    for bad, good in POST_CLEANUP.items():
        if bad in text:
            text = text.replace(bad, good)
    return text


def strip_fields(obj):
    """递归删掉要清理的字段。"""
    if isinstance(obj, list):
        return [strip_fields(x) for x in obj]
    if isinstance(obj, dict):
        return {k: strip_fields(v) for k, v in obj.items() if k not in DROP_KEYS}
    return obj


def assert_must_safe():
    """硬断言：名称替换不得改到任何 must 要点词。

    must 是「答案里该出现的关键词」，全部取自知识库条款原文。
    如果替换把某个 must 词改坏了，要点命中率会无声地掉下去——
    这是最容易被忽略、也最难发现的坑，所以在动手前先拦下来。
    """
    problems = []
    for setname in ["eval_set.json", "eval_set_real.json"]:
        p = ROOT / "data" / setname
        if not p.exists():
            continue
        for it in json.loads(p.read_text(encoding="utf-8")).get("items", []):
            for m in (it.get("must") or []):
                for name in NAME_MAP:
                    if name in str(m):
                        problems.append("%s / %s / must=%s 含 %s" % (setname, it.get("id"), m, name))
    if problems:
        print("\n❌ 中止：名称替换会改到 must 要点词")
        for x in problems:
            print("    - " + x)
        print("   请先把受影响的 must 词改回条款原文词，再跑本脚本。")
        return False
    print("must 要点安全检查：通过（无 must 词含待替换名称）")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not assert_must_safe():
        return 2

    # 1) 计划：移出仓库的文件（先算，因为它们不需要编号映射）
    move_out = []
    for p in sorted((ROOT / "data").glob("raw_corpus*.jsonl")):
        move_out.append(p)
    for p in sorted((ROOT / "data").glob("*.bak_*")):
        move_out.append(p)
    edge_tmp = [p for p in ROOT.iterdir() if p.is_dir() and p.name.startswith("_edge_tmp")]

    # 2) 收集真实编号
    real_ids = collect_real_ids(move_out)
    order = []
    ev_path = ROOT / "data" / "eval_set_real.json"
    if ev_path.exists():
        ev = json.loads(ev_path.read_text(encoding="utf-8"))
        for it in ev.get("items", []):
            if REAL_ID_RE.fullmatch(str(it.get("id", ""))):
                order.append(it["id"])
    id_map = build_id_map(real_ids, order)
    print("真实投诉编号：%d 个 → 映射为 RC-001 … RC-%03d" % (len(id_map), len(id_map)))

    print("移出仓库：%d 个原始语料/备份文件，%d 个浏览器临时目录" % (len(move_out), len(edge_tmp)))
    for p in move_out:
        print("    → %s" % p.relative_to(ROOT))

    # 3) 计划：会改写的文件
    targets = []
    for p in sorted(ROOT.rglob("*")):
        if not p.is_file() or "_edge_tmp" in p.parts:
            continue
        if p in move_out:
            continue
        if p.suffix.lower() not in TEXT_SUFFIXES:
            continue
        if p.name == "make_public_release.py":
            continue
        targets.append(p)
    print("会改写的文本文件：%d 个" % len(targets))

    if args.dry_run:
        print("\n[dry-run] 未做任何改动。")
        return 0

    # 4) 备份到仓库外（本地留底，公开仓库不留）
    PRIVATE.mkdir(parents=True, exist_ok=True)
    bak_dir = PRIVATE / "files_backup"
    bak_dir.mkdir(exist_ok=True)
    for p in targets:
        rel = p.relative_to(ROOT)
        dst = bak_dir / rel
        if dst.exists():
            continue          # 已有原始备份就不覆盖（脚本可重复跑，不能把原始件冲掉）
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(p), str(dst))
    for p in move_out:
        dst = PRIVATE / "moved_out" / p.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(p), str(dst))
    for p in edge_tmp:
        shutil.rmtree(str(p), ignore_errors=True)
    print("\n备份完成 → %s" % PRIVATE)

    # 5) 改写文本文件：编号映射 + 名称映射 + 去签名 URL
    changed = 0
    id_hits = 0
    name_hits = 0
    url_hits = 0
    for p in targets:
        try:
            txt = p.read_text(encoding="utf-8")
        except Exception:  # noqa: BLE001
            continue
        orig = txt
        for old, new in id_map.items():
            n = txt.count(old)
            if n:
                id_hits += n
                txt = txt.replace(old, new)
        new_txt = apply_names(txt)
        if new_txt != txt:
            name_hits += 1
            txt = new_txt
        txt2 = SIGNED_URL_RE.sub("[原始链接已移除]", txt)
        if txt2 != txt:
            url_hits += 1
            txt = txt2
        if txt != orig:
            p.write_text(txt, encoding="utf-8")
            changed += 1
    print("改写文件 %d 个（编号替换 %d 处、含真实名的文件 %d 个、签名 URL %d 处）"
          % (changed, id_hits, name_hits, url_hits))

    # 6) 结构化文件：删字段
    struct_done = 0
    for name in ["eval_set_real_new_candidates.json", "eval_set_real_new_labeled.json",
                 "eval_set_real_new_labeled_pro.json", "eval_set_real_new_labeled_adjudicated.json"]:
        p = ROOT / "data" / name
        if not p.exists():
            continue
        obj = json.loads(p.read_text(encoding="utf-8"))
        p.write_text(json.dumps(strip_fields(obj), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        struct_done += 1
    print("字段级清理：%d 个中间文件已删除 merchant/url/_source_text/_source_url" % struct_done)

    # 7) 结果目录里的 label_agreement.json 也带编号，同样已由文本替换处理
    print("\n完成。下一步建议：")
    print("  1) python build.py                       # 重建 index.html（内含评测集）")
    print("  2) python scripts/rescore_all.py --pattern \"20261130_*_n?.json\" --dataset auto")
    print("  3) python scripts/summarize_matrix.py --pattern \"20261130_*_n?.md\" \\")
    print("       --out results/matrix_20261130.md --json-out results/matrix_20261130.json")
    print("  4) python scripts/verify_results.py --strict")
    print("  5) python scripts/shoot_preview.py        # 检索数字可能变，截图要重拍")
    return 0


if __name__ == "__main__":
    sys.exit(main())
