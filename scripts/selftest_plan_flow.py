#!/usr/bin/env python3
"""计划编号（薄请求续排）生命周期黑盒自测。

对正在运行的服务做 HTTP 验证，覆盖任务要求的关键链路：

  * 初排返回固定长度 plan_id（先保存输入+接入序列，再发编号）；
  * 新版续排只发 {plan_id, assoc_id}，结果与默认示例叙事一致（8 按时，R8/R9 逾期）；
  * 两个初排编号（模拟两个页面）各自点 J1，互不串号；
  * 旧版完整请求 /api/reschedule 仍被接受；
  * 未知/非法编号返回 code=plan_not_found 且提示“重新初排”；
  * 可选 --expiry-check：对一个以短 TTL（如 COLDSTORE_PLAN_TTL_SECONDS=2）
    启动的服务，验证编号到期后返回 code=plan_expired 与重新初排提示，
    且重新初排可获得新编号。

用法：
  python scripts/selftest_plan_flow.py --base http://127.0.0.1:5000
  python scripts/selftest_plan_flow.py --base http://127.0.0.1:5003 --expiry-check
退出码 0 表示全部通过。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

HEX16 = re.compile(r"^[0-9a-f]{16}$")
CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" —— {detail}" if detail else ""))


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def get(self, path: str) -> tuple[int, dict]:
        with urllib.request.urlopen(f"{self.base}{path}", timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def post(self, path: str, payload: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))


def run(base: str, expiry_check: bool) -> int:
    c = Client(base)
    print("=" * 72)
    print(f"计划编号生命周期自测 · {base}")
    print("=" * 72)

    st, health = c.get("/api/health")
    check("GET /api/health 200 且上报 plan_store",
          st == 200 and health.get("ok") and "plan_store" in health,
          json.dumps(health.get("plan_store", {}), ensure_ascii=False))
    ttl = health.get("plan_store", {}).get("ttl_seconds")
    check("默认 TTL 为 900 秒（15 分钟），短 TTL 服务则按环境值",
          isinstance(ttl, (int, float)) and ttl > 0, f"ttl={ttl}")

    # 1. 初排 + 固定长度编号
    st, defaults = c.get("/api/defaults")
    cfg = defaults["config"]
    st, plan = c.post("/api/plan", cfg)
    pid = plan.get("plan_id")
    check("POST /api/plan 200 且返回 16 位十六进制固定长度 plan_id",
          st == 200 and plan.get("ok") and bool(HEX16.match(pid or "")),
          f"status={st} pid={pid}")
    check("初排叙事不变：9 按时 / R8 逾期 / J1 assoc_start=14",
          plan.get("stats", {}).get("on_time") == 9
          and [o["id"] for o in plan.get("overdue", [])] == ["R8"]
          and plan["associations"][0]["assoc_id"] == "J1"
          and plan["associations"][0]["t"] == 14)
    check("响应带 TTL/到期时间元信息",
          plan.get("ttl_seconds") == ttl and plan.get("expires_at", 0) > plan.get("created_at", 0))

    # 2. 薄请求续排（只有 plan_id + assoc_id）
    st, rs = c.post("/api/reschedule", {"plan_id": pid, "assoc_id": "J1"})
    check("薄请求续排 200 且结果为 8 按时 / R8,R9 逾期 / 失败 t=14",
          st == 200 and rs.get("ok") and rs.get("plan_id") == pid
          and rs.get("failure", {}).get("t") == 14
          and rs.get("stats", {}).get("on_time") == 8
          and [o["id"] for o in rs.get("overdue", [])] == ["R8", "R9"],
          f"status={st} code={rs.get('code')}")

    # 3. 两个页面：第二个编号独立续排
    st, plan2 = c.post("/api/plan", cfg)
    pid2 = plan2.get("plan_id")
    st, rs2 = c.post("/api/reschedule", {"plan_id": pid2, "assoc_id": "J1"})
    check("双页：第二编号不同且各自续排成功",
          pid2 and pid2 != pid and st == 200 and rs2.get("plan_id") == pid2
          and rs2.get("stats", {}).get("on_time") == 8,
          f"pid1={pid} pid2={pid2}")

    # 4. 旧版完整请求兼容
    st, legacy = c.post("/api/reschedule", {
        "config": cfg, "joins": plan["joins"], "assoc_id": "J1",
    })
    check("旧版完整请求仍被接受（8 按时）",
          st == 200 and legacy.get("ok") and legacy.get("stats", {}).get("on_time") == 8,
          f"status={st}")

    # 5. 编号失效契约
    st, bad = c.post("/api/reschedule", {"plan_id": "0" * 16, "assoc_id": "J1"})
    check("未知编号 → 400 plan_not_found + 重新初排提示",
          st == 400 and bad.get("code") == "plan_not_found"
          and "重新" in bad.get("error", ""),
          f"status={st} body={bad.get('error')}")
    st, malformed = c.post("/api/reschedule", {"plan_id": "J1", "assoc_id": "J1"})
    check("非法编号 → 400 plan_not_found", st == 400 and malformed.get("code") == "plan_not_found")
    st, noassoc = c.post("/api/reschedule", {"plan_id": pid})
    check("凭编号续排缺少 assoc_id → 400 assoc_missing",
          st == 400 and noassoc.get("code") == "assoc_missing")

    # 6. 可选：真实过期（服务必须以很短 TTL 启动，如 COLDSTORE_PLAN_TTL_SECONDS=2）
    if expiry_check:
        short_ttl = float(ttl or 2)
        st, ep_plan = c.post("/api/plan", cfg)
        ep_pid = ep_plan.get("plan_id")
        st, ep_ok = c.post("/api/reschedule", {"plan_id": ep_pid, "assoc_id": "J1"})
        check("短 TTL 服务：刚生成的编号可立即续排",
              st == 200 and ep_ok.get("ok"), f"ttl={short_ttl}")
        wait = max(short_ttl + 1.5, 2.5)
        print(f"… 等待 {wait:.1f}s 让编号过期（服务端 TTL={short_ttl}s）")
        time.sleep(wait)
        st, expired = c.post("/api/reschedule", {"plan_id": ep_pid, "assoc_id": "J1"})
        check("过期编号 → 400 plan_expired + 重新初排提示",
              st == 400 and expired.get("code") == "plan_expired"
              and "重新" in expired.get("error", ""),
              f"status={st} code={expired.get('code')} error={expired.get('error')}")
        st, new_plan = c.post("/api/plan", cfg)
        new_pid = new_plan.get("plan_id")
        st, new_rs = c.post("/api/reschedule", {"plan_id": new_pid, "assoc_id": "J1"})
        check("过期后重新初排获得新编号且续排成功（清理/复用闭环）",
              new_pid and new_pid != ep_pid and st == 200 and new_rs.get("stats", {}).get("on_time") == 8,
              f"{ep_pid} -> {new_pid}")

    return _summary()


def _summary() -> int:
    total = len(CHECKS)
    passed = sum(1 for _, ok, _ in CHECKS if ok)
    print("=" * 72)
    print(f"计划编号自测结果：{passed}/{total} 项通过")
    if passed != total:
        for name, ok, detail in CHECKS:
            if not ok:
                print(f"  - FAIL {name} {detail}")
        return 1
    print("全部通过 ✅")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:5000")
    parser.add_argument("--expiry-check", action="store_true",
                        help="对短 TTL 服务执行真实过期验证（服务需以 COLDSTORE_PLAN_TTL_SECONDS 启动）")
    args = parser.parse_args()
    try:
        return run(args.base, args.expiry_check)
    except urllib.error.URLError as exc:
        print(f"无法连接 {args.base}：{exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
