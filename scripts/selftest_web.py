#!/usr/bin/env python3
"""网页自测脚本：按浏览器真实调用顺序验证初排与失败续排。

两种运行方式：
  1) 对已启动的服务做黑盒 HTTP 自测（默认）：
       python scripts/selftest_web.py --base http://127.0.0.1:5000
     （服务可用 `python app.py` 或 `docker compose up --build` 启动）
  2) 进程内 Flask test client 自测（无需端口）：
       python scripts/selftest_web.py --inproc

脚本会：抓取首页与静态资源 → 取 /api/defaults → POST /api/plan 生成初排 →
取第一个关联 → POST /api/reschedule 模拟点击失败续排 → 核对关键语义与数据。
退出码 0 表示全部断言通过。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" —— {detail}" if detail else ""))


class HttpBrowser:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def get(self, path: str) -> tuple[int, str]:
        with urllib.request.urlopen(f"{self.base}{path}", timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")

    def post_json(self, path: str, payload: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:  # type: ignore[attr-defined]
            return exc.code, json.loads(exc.read().decode("utf-8"))


class InprocBrowser:
    def __init__(self):
        from app import create_app

        self.client = create_app().test_client()

    def get(self, path: str) -> tuple[int, str]:
        resp = self.client.get(path)
        return resp.status_code, resp.get_data(as_text=True)

    def post_json(self, path: str, payload: dict) -> tuple[int, dict]:
        resp = self.client.post(path, json=payload)
        return resp.status_code, resp.get_json()


def run(browser) -> int:
    print("=" * 72)
    print("冷库门 Wi-Fi 演练页 · 网页自测（初排 + 失败续排）")
    print("=" * 72)

    # 1. 首页与静态资源
    status, html = browser.get("/")
    check("GET / 返回 200", status == 200, f"status={status}")
    for marker in ['id="configForm"', 'id="recordRows"', 'id="timelineList"',
                   'id="gantt"', 'id="planBtn"', 'id="failureBanner"',
                   "/api/plan", "/api/reschedule"]:
        check(f"首页包含控件/接口标记 {marker!r}", marker in html)
    check("首页注入了示例配置 JSON", 'id="default-config"' in html and "冷库门外侧 AP-B" in html)

    for asset in ["/static/js/app.js", "/static/css/styles.css"]:
        st, body = browser.get(asset)
        check(f"静态资源 {asset} 可访问", st == 200 and len(body) > 500, f"{len(body)} bytes")
    st, js = browser.get("/static/js/app.js")
    check("前端包含关联点击委托与续排调用",
          "data-assoc-id" in js and "/api/reschedule" in js and "simulateFailure" in js)
    check("前端续排改为薄请求（只发 plan_id + assoc_id）",
          "plan_id: currentPlanId" in js and "showPlanInvalid" in js
          and "plan_expired" in js)

    # 2. 默认配置
    st, body = browser.get("/api/defaults")
    defaults = json.loads(body) if isinstance(body, str) else body
    cfg = defaults["config"]
    check("GET /api/defaults 两个 AP + 10 笔记录",
          defaults["ok"] and len(cfg["aps"]) == 2 and len(cfg["records"]) == 10)

    # 3. 初排（等价于页面加载后自动点击“生成最优初排”）
    st, plan = browser.post_json("/api/plan", cfg)
    check("POST /api/plan 返回 200 且 ok", st == 200 and plan.get("ok") is True, f"status={st}")
    if not plan.get("ok"):
        print("初排失败：", plan)
        return _summary()

    s = plan["stats"]
    print("\n— 初排统计 —")
    print(json.dumps(s, ensure_ascii=False))
    check("初排按时 9 笔", s["on_time"] == 9, f"on_time={s['on_time']}")
    check("初排逾期 1 笔且为 R8",
          s["overdue_count"] == 1 and [o["id"] for o in plan["overdue"]] == ["R8"],
          str([o["id"] for o in plan["overdue"]]))
    check("初排时间线 61 行（0..60s）", len(plan["rows"]) == 61)
    check("初排含 1 个可点选关联 J1（assoc_start=14）",
          len(plan["associations"]) == 1 and plan["associations"][0]["assoc_id"] == "J1"
          and plan["associations"][0]["t"] == 14,
          str(plan["associations"]))
    j1 = plan["joins"][0]
    check("J1 为 12s 开始扫描、14s 开始关联、17s 接通 AP-B",
          (j1["start"], j1["assoc_start"], j1["end"], j1["target"]) == (12, 14, 17, "ap2"),
          str({k: j1[k] for k in ("start", "assoc_start", "end", "target")}))
    delivered_at = {d["id"]: d["delivered_at"] for d in plan["delivered"]}
    check("初排关键送达时刻符合预期",
          delivered_at == {"R1": 0, "R2": 1, "R3": 2, "R4": 4, "R5": 6, "R6": 9,
                           "R7": 11, "R9": 17, "R10": 18},
          str(delivered_at))

    # 时间线中确实存在可点击的关联行数据
    assoc_rows = [r for r in plan["rows"] if r.get("assoc_id") == "J1"]
    check("时间线有 3 行 J1 关联段（t=14,15,16）",
          [r["t"] for r in assoc_rows] == [14, 15, 16], str([r["t"] for r in assoc_rows]))

    # 3b. 初排必须先落盘并发放固定长度计划编号（慢网薄请求的凭据）
    pid = plan.get("plan_id")
    check("POST /api/plan 返回固定长度 plan_id（16 位十六进制）",
          isinstance(pid, str) and len(pid) == 16
          and all(c in "0123456789abcdef" for c in pid),
          f"plan_id={pid!r}")
    check("plan_id 等价键与 15 分钟 TTL 元信息齐全",
          plan.get("plan_no") == pid and plan.get("plan_code") == pid
          and plan.get("ttl_seconds") == 900
          and plan.get("expires_at", 0) - plan.get("created_at", 0) == 900)

    # 3c. 第二个“页面”再次初排：得到不同编号，但同输入结果一致（双页各自独立）
    st, plan2 = browser.post_json("/api/plan", cfg)
    pid2 = plan2.get("plan_id")
    check("第二页初排得到不同的固定长度编号",
          st == 200 and plan2.get("ok") and pid2 and pid2 != pid and len(pid2) == 16,
          f"pid1={pid} pid2={pid2}")

    # 4. 模拟在时间线上点选 J1 关联（新前端：只上传计划编号 + 关联号）
    assoc_id = plan["associations"][0]["assoc_id"]
    st, rs = browser.post_json("/api/reschedule", {
        "plan_id": pid,
        "assoc_id": assoc_id,
    })
    check("薄请求 {plan_id, assoc_id} 调用 /api/reschedule 返回 200 且 ok",
          st == 200 and rs.get("ok") is True, f"status={st} payload=plan_id+{assoc_id}")
    if not rs.get("ok"):
        print("续排失败：", rs)
        return _summary()

    print("\n— 失败续排统计 —")
    print(json.dumps(rs["stats"], ensure_ascii=False))
    print("失败事件：", rs["failure"]["message"])
    print("保留送达：", [(d["id"], d["delivered_at"]) for d in rs["preserved"]])
    print("最终逾期：", [(o["id"], o["scan_time"], o["deadline"]) for o in rs["overdue"]])

    check("失败时刻为第 14s", rs["failure"]["t"] == 14)
    check("保留 7 笔已送达（R1..R7）",
          [d["id"] for d in rs["preserved"]] == ["R1", "R2", "R3", "R4", "R5", "R6", "R7"])
    initial_at = {d["id"]: d["delivered_at"] for d in plan["delivered"]}
    check("保留记录的送达时刻与初排一致",
          all(d["delivered_at"] == initial_at[d["id"]] for d in rs["preserved"]))
    check("续排后按时 8 笔", rs["stats"]["on_time"] == 8, f"on_time={rs['stats']['on_time']}")
    check("续排后逾期 2 笔（R8、R9）",
          [o["id"] for o in rs["overdue"]] == ["R8", "R9"],
          str([o["id"] for o in rs["overdue"]]))
    check("合并时间线仍为 61 行且 t=14 带失败标记",
          len(rs["rows"]) == 61 and any(r["t"] == 14 and r["failure"] for r in rs["rows"]))
    check("前缀 t<14 与初排完全一致",
          all(a["action"] == b["action"] and a["kind"] == b["kind"]
              for a, b in zip(plan["rows"][:14], rs["rows"][:14])))
    check("续排产生新接入序列 RS1（14s 开始，19s 完成）",
          any(j["id"] == "RS1" and (j["start"], j["end"]) == (14, 19) for j in rs["joins"]))
    final_at = {d["id"]: d["delivered_at"] for d in rs["delivered"]}
    check("续排阶段 R10 在 19s 送达", final_at.get("R10") == 19, str(final_at))
    check("薄请求响应回显同一 plan_id", rs.get("plan_id") == pid)

    # 4b. 第二页（pid2）也点 J1：各按自己的初排续算，结果与第一页一致且不串号
    st, rs2 = browser.post_json("/api/reschedule", {
        "plan_id": pid2, "assoc_id": assoc_id,
    })
    check("第二页凭自己的编号点 J1 续排成功（双页独立）",
          st == 200 and rs2.get("ok") and rs2.get("plan_id") == pid2
          and rs2["stats"]["on_time"] == 8
          and [o["id"] for o in rs2["overdue"]] == ["R8", "R9"],
          f"status={st}")

    # 4c. 旧版完整请求（config + joins + assoc_id）必须继续可用
    st, legacy = browser.post_json("/api/reschedule", {
        "config": cfg,
        "joins": plan["joins"],
        "assoc_id": assoc_id,
    })
    check("旧版完整请求 /api/reschedule 仍被接受且结果一致",
          st == 200 and legacy.get("ok") is True
          and legacy["stats"]["on_time"] == 8
          and [o["id"] for o in legacy["overdue"]] == ["R8", "R9"],
          f"status={st}")

    # 5. 错误契约
    st, bad = browser.post_json("/api/plan", {**cfg, "aps": [dict(cfg["aps"][0], end=99), cfg["aps"][1]]})
    check("非法输入返回 400 + ok=false", st == 400 and bad.get("ok") is False, bad.get("error", ""))
    st, bad2 = browser.post_json("/api/reschedule",
                                 {"config": cfg, "joins": plan["joins"], "assoc_id": "GHOST"})
    check("未知关联返回 400", st == 400 and bad2.get("ok") is False)
    st, badpid = browser.post_json("/api/reschedule",
                                   {"plan_id": "0" * 16, "assoc_id": "J1"})
    check("未知计划编号返回 400 + plan_not_found + 重新初排提示",
          st == 400 and badpid.get("ok") is False and badpid.get("code") == "plan_not_found"
          and "重新" in badpid.get("error", ""),
          f"status={st} body={badpid}")
    st, badpid2 = browser.post_json("/api/reschedule",
                                    {"plan_id": "J1", "assoc_id": "J1"})
    check("非法长度编号同样按编号失效处理",
          st == 400 and badpid2.get("code") == "plan_not_found")

    return _summary()


def _summary() -> int:
    total = len(CHECKS)
    passed = sum(1 for _, ok, _ in CHECKS if ok)
    print("=" * 72)
    print(f"自测结果：{passed}/{total} 项通过")
    if passed != total:
        print("失败项：")
        for name, ok, detail in CHECKS:
            if not ok:
                print(f"  - {name} {detail}")
        return 1
    print("全部通过 ✅")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:5000")
    parser.add_argument("--inproc", action="store_true", help="使用 Flask test client 进程内自测")
    args = parser.parse_args()
    browser = InprocBrowser() if args.inproc else HttpBrowser(args.base)
    try:
        return run(browser)
    except urllib.error.URLError as exc:  # type: ignore[attr-defined]
        print(f"无法连接 {args.base}：{exc}\n请先启动服务：/tmp/venv/bin/python app.py 或 docker compose up --build")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
