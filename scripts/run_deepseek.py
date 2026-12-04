# -*- coding: utf-8 -*-
"""用 DeepSeek API 批量跑客服 Agent 评测（可复现 · 带运行身份）。

设计原则
--------
1. **不在脚本里重复实现检索**——检索与 Prompt 组装由应用导出，脚本只负责按导出的
   system_prompt / user_prompt 调模型，避免 Python 与前端两套实现漂移。
2. **结果文件自带运行身份**——meta 里记录模型、base_url、Prompt 版本、思考模式、
   reasoning_effort、temperature、耗时、token 与成本。报告里的模型名来自这里，
   不是来自界面设置，避免"报告写的模型 ≠ 实际调用的模型"。
3. **失败也落盘**——失败的条目带着 error 字段写进结果文件，报告单列，可续跑。

模型名（重要）
--------------
`deepseek-chat` / `deepseek-reasoner` 已于 **2026-07-24 停用**，不在官方模型列表中。
当前可用：
  - `deepseek-flash`      DeepSeek-V4.1-Flash-1017，1M 上下文，$0.15/$0.60 每百万 token（离峰）
  - `deepseek-v4-pro`     DeepSeek-V4-Pro-0813，1M/384K，$0.66/$1.98 每百万 token（离峰）
思考模式参数：
  - 开关 `thinking: {"type": "enabled" | "disabled"}`（**默认开启**，默认 effort=high）
  - 强度 `reasoning_effort: "low" | "high" | "max"`
  - ⚠️ 思考模式下 **temperature / presence_penalty / frequency_penalty 不生效**（不报错但静默失效）。
    所以评测要可复现，必须 `thinking=disabled` + `temperature=0` + `top_p=1.0`。

完整流程
--------
1) 应用「批量评测」页点【导出检索上下文 (JSON)】，或直接跑：
   python scripts/export_contexts.py --prompt-version v3 --out ctx_v3.json
2) 本脚本跑模型：
   python scripts/run_deepseek.py ctx_v3.json
3) 回应用点【导入模型输出 (JSON)】，或直接跑（无头，自动出报告）：
   python scripts/run_pipeline.py --prompt-version v3 --model deepseek-flash

API Key：只从环境变量 DEEPSEEK_API_KEY 读，或放在项目根目录的 .env 里（DEEPSEEK_API_KEY=...）。
"""
import argparse
import json
import os
import pathlib
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROMPT_VERSIONS = [k for k in json.loads((ROOT / "data" / "prompts.json").read_text(encoding="utf-8")) if k != "meta"]
DEFAULT_BASE = os.environ.get("DEEPSEEK_BASE", "https://api.deepseek.com/v1")

# 2026-11 官方价格快照（每百万 token，离峰；峰时段翻倍）——仅用于成本估算，会随官方调整而变
PRICE = {
    "deepseek-flash": {"in": 0.15, "out": 0.60},
    "deepseek-v4-pro": {"in": 0.66, "out": 1.98},
}
KNOWN_MODELS = ["deepseek-flash", "deepseek-v4-pro"]
RETIRED_MODELS = ["deepseek-chat", "deepseek-reasoner"]


def load_key():
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if key:
        return key
    envf = ROOT / ".env"
    if envf.exists():
        for line in envf.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("DEEPSEEK_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def call_deepseek(base, key, model, system, user, temperature, top_p, max_tokens,
                  thinking, effort, retries=3):
    """返回 (obj, error, meta_row)"""
    body = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "response_format": {"type": "json_object"},
    }
    if thinking == "enabled":
        body["thinking"] = {"type": "enabled"}
        if effort:
            body["reasoning_effort"] = effort
    else:
        body["thinking"] = {"type": "disabled"}
        body["temperature"] = temperature
        body["top_p"] = top_p

    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions", data=data,
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
        method="POST",
    )
    last_err = None
    for attempt in range(retries):
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            dt = int((time.time() - t0) * 1000)
            msg = payload["choices"][0]["message"]
            raw = msg.get("content") or ""
            finish = payload["choices"][0].get("finish_reason")
            usage = payload.get("usage") or {}
            row_meta = {
                "latency_ms": dt,
                "finish_reason": finish,
                "usage": {
                    "prompt_tokens": usage.get("prompt_tokens"),
                    "completion_tokens": usage.get("completion_tokens"),
                    "total_tokens": usage.get("total_tokens"),
                },
                "reasoning_chars": len(msg.get("reasoning_content") or ""),
            }
            if not raw.strip():
                # 官方文档：JSON 模式下若输出无法识别为 JSON，会被替换成空格，content 可能全是空格
                last_err = "content 为空（JSON 模式无法识别输出时被替换为空格，finish_reason=%s）" % finish
                print("    ! %s，%d 秒后重试" % (last_err, 2 * (attempt + 1)))
                time.sleep(2 * (attempt + 1))
                continue
            cleaned = str(raw).replace("```json", "").replace("```", "").strip()
            s, e = cleaned.find("{"), cleaned.rfind("}")
            obj = json.loads(cleaned[s:e + 1] if s >= 0 else cleaned)
            if not obj.get("action"):
                last_err = "返回缺少 action 字段：" + str(raw)[:200]
                print("    ! %s，%d 秒后重试" % (last_err, 2 * (attempt + 1)))
                time.sleep(2 * (attempt + 1))
                continue
            return obj, None, row_meta
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            last_err = "HTTP %s %s" % (exc.code, detail)
            if exc.code in (400, 404) and model in RETIRED_MODELS:
                last_err += ("  ⚠️ 模型名 %s 已于 2026-07-24 停用；当前可用：%s"
                             % (model, " / ".join(KNOWN_MODELS)))
            if exc.code in (401, 403):
                last_err += "  ⚠️ 鉴权失败，检查 DEEPSEEK_API_KEY"
            print("    ! 第 %d 次失败：%s" % (attempt + 1, last_err))
            if exc.code in (400, 401, 403, 404):
                break
            time.sleep(2 * (attempt + 1))
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
            print("    ! 第 %d 次失败：%s，%d 秒后重试" % (attempt + 1, last_err, 2 * (attempt + 1)))
            time.sleep(2 * (attempt + 1))
    return None, last_err, {"latency_ms": None, "finish_reason": None, "usage": {}, "reasoning_chars": 0}


def pct(values, q):
    if not values:
        return None
    vs = sorted(values)
    k = max(0, min(len(vs) - 1, int(round((len(vs) - 1) * q))))
    return vs[k]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("contexts", help="应用导出的检索上下文 JSON")
    ap.add_argument("--out", default="", help="结果 JSON；默认写入 results/{日期}_{模型}_{Prompt版本}_{split}.json")
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--model", default="deepseek-flash", help="模型名，默认 deepseek-flash（deepseek-chat 已停用）")
    ap.add_argument("--thinking", default="disabled", choices=["disabled", "enabled"],
                    help="思考模式，默认 disabled（可复现）；enabled 时 temperature 不生效")
    ap.add_argument("--effort", default="high", choices=["low", "high", "max"], help="思考强度，仅 thinking=enabled 时生效")
    ap.add_argument("--temperature", type=float, default=0.0, help="仅非思考模式生效")
    ap.add_argument("--top-p", type=float, default=1.0)
    ap.add_argument("--max-tokens", type=int, default=900)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--sleep", type=float, default=0.2)
    ap.add_argument("--split", default="all", choices=["all", "dev", "holdout"], help="只跑某一部分")
    ap.add_argument("--dataset", default="synthetic", choices=["synthetic", "real"],
                    help="评测集来源，写进 meta 便于追溯：synthetic=自造，real=真实语料")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    key = load_key()
    if not key:
        print("缺少 API Key：请设置环境变量 DEEPSEEK_API_KEY，或在项目根目录放 .env（内容：DEEPSEEK_API_KEY=sk-...）")
        sys.exit(1)
    if args.model in RETIRED_MODELS:
        print("模型 %s 已于 2026-07-24 停用，请改用：%s" % (args.model, " / ".join(KNOWN_MODELS)))
        sys.exit(1)

    ctx_path = pathlib.Path(args.contexts)
    if not ctx_path.exists():
        alt = ROOT / args.contexts        # 相对路径按项目根目录再试一次（流水线从别处调用时需要）
        if alt.exists():
            ctx_path = alt
    if not ctx_path.exists():
        print("找不到文件：" + str(ctx_path))
        sys.exit(1)
    items = json.loads(ctx_path.read_text(encoding="utf-8"))
    if isinstance(items, dict):
        items = list(items.values())
    pv = items[0].get("prompt_version", "?")

    if args.split != "all":
        items = [it for it in items if it.get("split") == args.split]
        if not items:
            print("按 split=%s 过滤后没有样本" % args.split)
            sys.exit(1)

    stamp = datetime.now().strftime("%Y%m%d")
    out_name = args.out or ("results/%s_%s_%s_%s.json" % (stamp, args.model, pv, args.split))
    out_path = pathlib.Path(out_name)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)

    done = {}
    if args.resume and out_path.exists():
        try:
            for row in json.loads(out_path.read_text(encoding="utf-8")).get("rows", []):
                if row.get("id"):
                    done[str(row["id"])] = row
        except Exception:  # noqa: BLE001
            done = {}
        print("续跑：已有 %d 条结果" % len(done))

    rows = list(done.values())
    todo = [it for it in items if str(it.get("id")) not in done]
    started = datetime.now(timezone.utc)
    t_start = time.time()
    print("模型=%s thinking=%s effort=%s temperature=%s top_p=%s | prompt=%s | 待跑 %d 条"
          % (args.model, args.thinking, args.effort if args.thinking == "enabled" else "-",
             args.temperature if args.thinking == "disabled" else "(不生效)",
             args.top_p if args.thinking == "disabled" else "(不生效)", pv, len(todo)))

    def one(it):
        obj, err, meta = call_deepseek(args.base, key, args.model,
                                        it.get("system_prompt", ""), it.get("user_prompt", ""),
                                        args.temperature, args.top_p, args.max_tokens,
                                        args.thinking, args.effort)
        return it, obj, err, meta

    def handle(i, it, obj, err, meta):
        row = {"id": it.get("id"), "query": it.get("query"), "split": it.get("split")}
        row.update(meta)
        if obj is None:
            row["error"] = err
            print("  [%d/%d] %s 失败：%s" % (i, len(todo), it.get("id"), err))
        else:
            row.update(obj)
            print("  [%d/%d] %s → %s / %s / %s（%sms）" % (i, len(todo), it.get("id"),
                                                           obj.get("intent"), obj.get("attribution"),
                                                           obj.get("action"), meta.get("latency_ms")))
        rows.append(row)
        out_path.write_text(json.dumps({"meta": {}, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(args.sleep)

    if args.workers > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            for i, (it, obj, err, meta) in enumerate(ex.map(one, todo), 1):
                handle(i, it, obj, err, meta)
    else:
        for i, it in enumerate(todo, 1):
            it2, obj, err, meta = one(it)
            handle(i, it2, obj, err, meta)

    duration = time.time() - t_start
    ok = [r for r in rows if not r.get("error")]
    fail = [r for r in rows if r.get("error")]
    lat = [r["latency_ms"] for r in ok if r.get("latency_ms")]
    tin = sum((r.get("usage") or {}).get("prompt_tokens") or 0 for r in rows)
    tout = sum((r.get("usage") or {}).get("completion_tokens") or 0 for r in rows)
    price = PRICE.get(args.model, {"in": 0.0, "out": 0.0})
    cost = (tin / 1e6) * price["in"] + (tout / 1e6) * price["out"]

    meta = {
        "model": args.model,
        "base_url": args.base,
        "prompt_version": pv,
        "split": args.split,
        "dataset": args.dataset,
        "thinking": args.thinking,
        "reasoning_effort": args.effort if args.thinking == "enabled" else None,
        "temperature": args.temperature if args.thinking == "disabled" else None,
        "top_p": args.top_p if args.thinking == "disabled" else None,
        "temperature_effective": args.thinking == "disabled",
        "max_tokens": args.max_tokens,
        "started_at": started.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "duration_s": round(duration, 2),
        "n_total": len(items),
        "n_ok": len(ok),
        "n_fail": len(fail),
        "failed_ids": [r["id"] for r in fail],
        "latency_ms": {"p50": pct(lat, 0.5), "p95": pct(lat, 0.95),
                       "mean": round(statistics.fmean(lat), 1) if lat else None},
        "usage": {"prompt_tokens": tin, "completion_tokens": tout, "total_tokens": tin + tout},
        "cost_usd_offpeak_estimate": round(cost, 4),
        "price_per_1m_snapshot_2026_11": price,
        "runner": "scripts/run_deepseek.py",
        "note": "思考模式下 temperature/top_p 不生效（官方文档明示：设置不报错但无效）",
    }
    out_path.write_text(json.dumps({"meta": meta, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n完成：成功 %d / 失败 %d / 共 %d 条，用时 %.1fs" % (len(ok), len(fail), len(items), duration))
    print("延迟 P50=%sms P95=%sms | token in/out=%d/%d | 成本估算 $%.4f（离峰）"
          % (meta["latency_ms"]["p50"], meta["latency_ms"]["p95"], tin, tout, cost))
    print("结果文件（含运行身份 meta）：%s" % out_path)
    if fail:
        print("失败条目（已写入文件，可 --resume 续跑）：%s" % ", ".join(str(r["id"]) for r in fail))
    print("下一步：应用「批量评测」页 →【导入模型输出 (JSON)】选该文件；或直接跑 python scripts/run_pipeline.py 自动出报告")


if __name__ == "__main__":
    main()
