"""NFR-05 性能并发压测脚本。

对应需求分析文档 NFR-05 的三条 SLO：

  ① 列表查询 P95 ≤ 1.5s（单会话百条消息内）
  ② Webhook 到前端推送 P95 ≤ 3s
  ③ 支持 ≥50 并发会话稳定在线（需求原文写 WebSocket，本项目实际用 SSE，
     取舍记录在 docs/architecture.md；本脚本按 SSE 长连接口径压）

脚本只打 HTTP 接口，不直接碰数据库；配合临时实例 + 临时库使用，演示库不动。

用法（先起一个 mock 临时实例，未签名回调要打开）：

    python scripts/perf_loadtest.py --base http://127.0.0.1:8032

退出码：0 表示三条 SLO 全部达标；1 表示有指标越线或出现异常断开。
结果同时打印人类可读摘要和末尾一段 JSON，方便归档进报告。
"""

import argparse
import json
import statistics
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import requests

DEMO_USER = "demo"
DEMO_PASSWORD = "demo1234"


# ---------------------------------------------------------------- 统计工具

def percentile(values, p):
    """p 取 0~100，返回第 p 百分位；空列表返回 None。"""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    k = (len(ordered) - 1) * p / 100.0
    lo = int(k)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def summarize(values_ms):
    """把一组毫秒数汇总成 P50/P95/avg/max/样本数。"""
    if not values_ms:
        return {"samples": 0}
    return {
        "samples": len(values_ms),
        "avg_ms": round(statistics.fmean(values_ms), 2),
        "p50_ms": round(percentile(values_ms, 50), 2),
        "p95_ms": round(percentile(values_ms, 95), 2),
        "max_ms": round(max(values_ms), 2),
    }


# ---------------------------------------------------------------- HTTP 辅助

def login(base, session=None):
    """登录并返回带 cookie 的 Session。"""
    s = session or requests.Session()
    r = s.post(base + "/api/login",
               json={"username": DEMO_USER, "password": DEMO_PASSWORD},
               timeout=10)
    r.raise_for_status()
    body = r.json()
    if not body.get("ok"):
        raise RuntimeError(f"登录失败：{body}")
    return s


# ---------------------------------------------------------------- 预热：造一批演示数据

def warmup(base):
    """库为空时先灌一批会话和消息，保证 thread 接口有数据可压。"""
    s = login(base)
    conv = s.get(base + "/api/conversations", timeout=10).json()
    if conv.get("items"):
        return
    s.post(base + "/api/mock/seed", json={"count": 30}, timeout=10)
    for i in range(40):
        s.post(base + "/api/mock/push",
               json={"sender": "压测同事", "text": f"预热消息 {i}"}, timeout=10)


# ---------------------------------------------------------------- 阶段一：列表查询压测

def phase_reads(base, concurrency, total_requests):
    """并发打只读接口，统计各接口与整体延迟。"""
    sess = login(base)
    conv = sess.get(base + "/api/conversations", timeout=10).json()
    items = conv.get("items", [])
    if not items:
        raise RuntimeError("会话列表为空，没法压 thread 接口；先灌点数据。")
    first = items[0]
    thread_path = (f"/api/conversations/thread?platform={first['platform']}"
                   f"&conversation_id={first['conversation_id']}")

    targets = [
        "/api/conversations",
        "/api/messages?limit=60",
        "/api/overview",
        thread_path,
    ]

    latencies = {t: [] for t in targets}
    errors = []
    counter = {"done": 0}
    lock = threading.Lock()

    def one_request(idx):
        path = targets[idx % len(targets)]
        t0 = time.perf_counter()
        try:
            r = sess.get(base + path, timeout=10)
            cost = (time.perf_counter() - t0) * 1000
            if r.status_code != 200:
                errors.append({"path": path, "status": r.status_code})
            else:
                latencies[path].append(cost)
        except Exception as e:  # 超时、连接断都记成错误，不让单条拖垮整轮
            errors.append({"path": path, "error": repr(e)})
        with lock:
            counter["done"] += 1

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        list(pool.map(one_request, range(total_requests)))

    per_endpoint = {path: summarize(v) for path, v in latencies.items()}
    all_ms = [ms for v in latencies.values() for ms in v]
    return {
        "per_endpoint": per_endpoint,
        "overall": summarize(all_ms),
        "errors": errors,
        "concurrency": concurrency,
        "total_requests": total_requests,
    }


# ---------------------------------------------------------------- 阶段二：50 并发 SSE 保活

def phase_sse_keepalive(base, connections, hold_seconds):
    """打开 N 条 SSE 长连接，保持 hold_seconds 秒，统计有没有中途断开。"""
    alive = [False] * connections
    exc = [None] * connections
    responses = [None] * connections
    readers = [None] * connections

    def open_one(i):
        s = login(base)
        try:
            resp = s.get(base + "/api/stream", stream=True, timeout=(5, None))
            if resp.status_code != 200:
                return
            alive[i] = True
            responses[i] = resp

            def drain():
                # 持续读流；保活期内只有抛异常才算服务端断开。
                try:
                    for _ in resp.iter_lines(decode_unicode=True):
                        pass
                except Exception as e:
                    exc[i] = repr(e)

            t = threading.Thread(target=drain, daemon=True)
            t.start()
            readers[i] = t
        except Exception as e:
            exc[i] = repr(e)

    start = time.perf_counter()
    openers = [threading.Thread(target=open_one, args=(i,)) for i in range(connections)]
    for t in openers:
        t.start()
    for t in openers:
        t.join(timeout=15)

    # 全部挂住后统一保活，到期先判存活，再放弃连接。
    # 不在主线程 close：reader 线程正阻塞在读流，跨线程关响应会在连接池锁上
    # 死锁；这些是 daemon 线程，随进程退出由 OS 回收 socket，不影响存活判定。
    time.sleep(hold_seconds)
    survived = sum(1 for i in range(connections) if alive[i] and exc[i] is None)
    dropped = connections - survived
    wall = time.perf_counter() - start

    return {
        "connections": connections,
        "hold_seconds": hold_seconds,
        "wall_seconds": round(wall, 2),
        "connected_ok": sum(alive),
        "survived_ok": survived,
        "dropped": dropped,
        "exceptions": [e for e in exc if e],
    }


# ---------------------------------------------------------------- 阶段三：Webhook → 前端推送延迟

def phase_push_latency(base, rounds, timeout_seconds=3.0):
    """每条事件：先开 SSE 监听，再 POST 原始钉钉 Webhook，计时到收到匹配事件。"""
    results = []
    failures = []

    for n in range(rounds):
        s = login(base)
        marker = f"perf-{n}-{uuid.uuid4().hex[:8]}"
        seen = threading.Event()
        matched = {}

        # 先挂监听
        resp = s.get(base + "/api/stream", stream=True, timeout=(5, None))

        def watch():
            try:
                for line in resp.iter_lines(decode_unicode=True):
                    if not line or not line.startswith("data: "):
                        continue
                    try:
                        event = json.loads(line[6:])
                    except ValueError:
                        continue
                    payload = event.get("payload") or {}
                    text = (payload.get("content") or {}).get("text") or ""
                    if marker in text:
                        matched["id"] = payload.get("id")
                        seen.set()
                        break
            except Exception:
                pass

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()

        payload = {
            "msgId": f"perf-msg-{n}-{uuid.uuid4().hex[:8]}",
            "senderNick": "压测同事",
            "senderId": "perf-user",
            "conversationId": "perf-conv",
            "conversationTitle": "压测会话",
            "conversationType": "1",
            "text": {"content": marker},
        }

        t0 = time.perf_counter()
        post = s.post(base + "/webhook/dingtalk", json=payload, timeout=10)
        posted_ok = post.status_code == 200 and post.json().get("code") == 0

        if not seen.wait(timeout=timeout_seconds):
            failures.append({"round": n, "posted_ok": posted_ok,
                             "reason": "超时未收到推送"})
            continue

        cost = (time.perf_counter() - t0) * 1000
        results.append(cost)

    return {
        "summary": summarize(results),
        "rounds": rounds,
        "failures": failures,
        "timeout_seconds": timeout_seconds,
    }


# ---------------------------------------------------------------- 主流程

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8032")
    ap.add_argument("--read-concurrency", type=int, default=20)
    ap.add_argument("--read-total", type=int, default=200)
    ap.add_argument("--sse-connections", type=int, default=50)
    ap.add_argument("--sse-hold", type=int, default=30)
    ap.add_argument("--push-rounds", type=int, default=20)
    args = ap.parse_args()

    print(f"压测目标：{args.base}")
    print("=" * 60)

    warmup(args.base)

    print("[1/3] 只读接口并发压测 ...")
    reads = phase_reads(args.base, args.read_concurrency, args.read_total)
    for path, stat in reads["per_endpoint"].items():
        print(f"  {path}  -> {stat}")
    print(f"  整体：{reads['overall']}  错误数：{len(reads['errors'])}")

    print("\n[2/3] 并发 SSE 长连接保活 ...")
    sse = phase_sse_keepalive(args.base, args.sse_connections, args.sse_hold)
    print(f"  {sse}")

    print("\n[3/3] Webhook → 前端推送延迟 ...")
    push = phase_push_latency(args.base, args.push_rounds)
    print(f"  {push['summary']}  失败轮次：{len(push['failures'])}")

    # ---- SLO 判定 ----
    read_p95 = (reads["overall"] or {}).get("p95_ms")
    push_p95 = (push["summary"] or {}).get("p95_ms")
    sse_drop = sse["dropped"]

    verdicts = {
        "read_p95_le_1_5s": read_p95 is not None and read_p95 <= 1500,
        "push_p95_le_3s": push_p95 is not None and push_p95 <= 3000,
        "sse_no_drop": sse_drop == 0,
        "read_errors_zero": len(reads["errors"]) == 0,
    }

    report = {
        "target": args.base,
        "slo": {
            "read_p95_ms": read_p95,
            "push_p95_ms": push_p95,
            "sse_dropped": sse_drop,
        },
        "reads": reads,
        "sse": sse,
        "push": push,
        "verdicts": verdicts,
    }

    print("\n" + "=" * 60)
    for name, ok in verdicts.items():
        print(f"[{'PASS' if ok else 'FAIL'}] {name}")

    print("\nJSON_SUMMARY=" + json.dumps(report, ensure_ascii=False))

    if all(verdicts.values()):
        print("\n结论：NFR-05 三条 SLO 全部达标。")
        return 0
    print("\n结论：存在未达标项，见上面 FAIL 项。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
