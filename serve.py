# -*- coding: utf-8 -*-
"""分诊台 Triager 本地服务。

用途：
1. 用 http://127.0.0.1:8777 打开 index.html —— 解决 file:// 直接双击时 fetch 本地 JSON 被 CORS 拦截的问题。
2. 提供 POST /api/chat 的「mock 模型」接口，用于离线联调整条 LLM 链路（不消耗 API）。
3. 提供 POST /api/proxy 反向代理，把浏览器直连第三方 API 的 CORS 问题一并绕开。

用法：
    python serve.py
    然后浏览器打开 http://127.0.0.1:8777/

可选环境变量（用于 /api/proxy 透传真实模型）：
    TRIAGER_LLM_BASE   例如 https://api.deepseek.com/v1
    TRIAGER_LLM_KEY    例如 sk-xxxx
"""
import json
import os
import re
import pathlib
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent
KB = json.loads((ROOT / "data" / "knowledge.json").read_text(encoding="utf-8"))
GAP = json.loads((ROOT / "data" / "gap_terms.json").read_text(encoding="utf-8"))
ENTRIES = {e["id"]: e for e in KB["entries"]}
INTENTS = {i["id"]: i for i in KB["intents"]}

BUG_RE = re.compile(r"(报错|错误|失败|闪退|白屏|超时|重复扣|扣了款|金额不对|点了没反应|支付失败|提交不了|异常|卡在)")
RUNTIME_RE = re.compile(r"(帮我查|帮我取消|帮我下单|我的快递|我的订单|到哪了|补货|开团|砍一刀|自动续费|扣了我|查一下|取消|改地址|查退款|去医院|就医|拉肚子|中毒|食品安全)")
UX_RE = re.compile(r"(找不到|怎么没|没看到|看不到|按钮|入口|凭什么|为什么只|提示不可用|用不了|没有我|显示有货|提示无货|在哪找|哪里找)")
OOS_RE = re.compile(r"(推荐|算一下|哪个更|哪款|买哪|帮我选|划算|什么牌子|值不值)")
ENTITY_RE = re.compile(r"(订单|单号|发票|快递|包裹|商品|产品|规格|型号|颜色|尺码|会员|券|积分|地址|手机号|微信|版本|\d{6,})")
VAGUE_INTENTS = {"refund_apply", "delivery_area", "complaint"}
EMOTION_RE = re.compile(r"(投诉|失望|垃圾|差评|恶心|无语)")


def score_entry(entry, query):
    q = query.lower()
    score = 0.0
    hits = []
    for kw in entry.get("keywords", []):
        if kw and str(kw).lower() in q:
            score += 1 + 0.6 * len(kw)
            hits.append(kw)
    title = str(entry.get("title", "")).lower()
    if title and title in q:
        score += 3
    return score, hits


def retrieve(query, topk=3):
    scored = []
    for e in KB["entries"]:
        s, h = score_entry(e, query)
        if s > 0:
            scored.append((s, h, e))
    scored.sort(key=lambda x: -x[0])
    return scored[:topk]


def classify(query, hits, intent):
    if BUG_RE.search(query):
        return "ENGINEERING_BUG"
    if intent == "shipping_delay" and "预售" in query:
        return "MODEL_BOUNDARY"
    if RUNTIME_RE.search(query):
        return "MODEL_BOUNDARY"
    if OOS_RE.search(query):
        return "MODEL_BOUNDARY"
    if not hits:
        return "KNOWLEDGE_GAP"
    has_entity = bool(ENTITY_RE.search(query))
    if not has_entity and intent in VAGUE_INTENTS and (len(query) <= 10 or EMOTION_RE.search(query)):
        return "USER_VAGUE"
    if not has_entity and len(query) <= 5:
        return "USER_VAGUE"
    if UX_RE.search(query):
        return "PRODUCT_UX"
    for t in GAP["terms"]:
        if t["term"] in query:
            return "KNOWLEDGE_GAP"
    return "NORMAL"


ACTION = {
    "NORMAL": "ANSWER",
    "PRODUCT_UX": "ANSWER",
    "USER_VAGUE": "CLARIFY",
    "KNOWLEDGE_GAP": "ESCALATE",
    "MODEL_BOUNDARY": "ESCALATE",
    "ENGINEERING_BUG": "ESCALATE",
}
CLARIFY = {
    "refund_apply": "为了帮您准确查询，方便提供一下订单号吗？（在小程序「我的-我的订单」可以看到）",
    "delivery_area": "麻烦提供一下收货地址（省市区即可），我帮您查一下是否在配送范围内？",
    "complaint": "为了帮您准确转达，麻烦说明一下具体投诉事项（如订单号、问题现象）？",
}
ESC_FIELDS = {}


def mock_llm(payload):
    query = payload.get("query", "")
    hits = retrieve(query, 3)
    if hits:
        intent = hits[0][2]["intent"]
    else:
        intent = "OUT_OF_SCOPE"
    attr = classify(query, hits, intent)
    action = ACTION[attr]
    need = []
    if action == "ANSWER":
        body = "\n".join("· " + e["title"] + "：" + e["content"] for _, _, e in hits[:2])
        answer = body if body else "这个问题我暂时查不到准确口径，已为你转接人工客服确认。"
    elif action == "CLARIFY":
        answer = CLARIFY.get(intent, "麻烦补充一下订单号或商品名称，我才能准确查询～")
    else:
        answer = "已为您转接人工客服，稍等片刻。"
        need = ["订单号", "问题发生时间", "截图"]
    reason = {
        "NORMAL": "知识库命中且口径明确",
        "PRODUCT_UX": "用户卡在入口/文案/规则理解上，而非知识缺失",
        "USER_VAGUE": "缺少必要参数，先追问一次",
        "KNOWLEDGE_GAP": "命中缺口词表或检索未命中，知识库无对应条款",
        "MODEL_BOUNDARY": "涉及账户级操作或实时数据，模型无权限",
        "ENGINEERING_BUG": "命中故障特征词，派发研发工单",
    }[attr]
    return {
        "intent": intent,
        "attribution": attr,
        "action": action,
        "confidence": 0.82,
        "answer": answer,
        "reason": reason,
        "need_info": need,
    }


def _safe_target(name, suffix):
    """只允许写到项目根目录内（含 results/ 等子目录），拒绝路径穿越。"""
    if not name or ".." in name or name.startswith(("/", "\\")):
        return None
    if not name.endswith(suffix):
        return None
    target = (ROOT / name).resolve()
    try:
        target.relative_to(ROOT.resolve())
    except ValueError:
        return None
    return target


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT), **kw)

    def log_message(self, fmt, *args):  # 安静一点
        pass

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {}

        if self.path == "/api/chat":
            try:
                obj = mock_llm(payload)
            except Exception as exc:  # noqa: BLE001
                self._json(500, {"error": str(exc)})
                return
            self._json(200, {"content": json.dumps(obj, ensure_ascii=False)})
            return

        if self.path == "/api/save_text":
            # 无头导入后把生成的 MD 报告写回磁盘（供 run_pipeline.py 一键出报告）
            name = str(payload.get("name") or "report.md")
            target = _safe_target(name, ".md")
            if target is None:
                self._json(400, {"error": "非法文件名"})
                return
            text = payload.get("text")
            if not isinstance(text, str) or not text.strip():
                self._json(400, {"error": "text 必须是非空字符串"})
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            self._json(200, {"ok": True, "path": str(target), "chars": len(text)})
            return

        if self.path == "/api/save_json":
            # 供无头浏览器把导出的检索上下文回写成文件（避免人工点按钮）
            name = str(payload.get("name") or "retrieval_contexts.json")
            target = _safe_target(name, ".json")
            if target is None:
                self._json(400, {"error": "非法文件名"})
                return
            data = payload.get("data")
            if not isinstance(data, list) or not data:
                self._json(400, {"error": "data 必须是非空数组"})
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            self._json(200, {"ok": True, "path": str(target), "count": len(data)})
            return

        if self.path == "/api/proxy":
            url = payload.get("url", "")
            if not url.startswith("http://") and not url.startswith("https://"):
                self._json(400, {"error": "仅允许 http/https"})
                return
            body = json.dumps(payload.get("body", {})).encode("utf-8")
            headers = {"Content-Type": "application/json"}
            key = payload.get("apiKey") or os.environ.get("TRIAGER_LLM_KEY") or ""
            if key:
                headers["Authorization"] = "Bearer " + key
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=90) as resp:
                    data = resp.read().decode("utf-8", "replace")
                self._json(200, {"raw": data})
            except urllib.error.HTTPError as exc:
                self._json(exc.code, {"error": exc.reason, "raw": exc.read().decode("utf-8", "replace")})
            except Exception as exc:  # noqa: BLE001
                self._json(502, {"error": str(exc)})
            return

        self._json(404, {"error": "not found"})


if __name__ == "__main__":
    port = int(os.environ.get("TRIAGER_PORT", "8777"))
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print("Triager running at http://127.0.0.1:%d/" % port)
    srv.serve_forever()
