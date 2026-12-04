"""simengine 语义与最优性测试。"""
import random

import pytest

import simengine as E


def cfg_from(raw, horizon_override=None):
    cfg = E.normalize_config(raw)
    if horizon_override is not None:
        cfg["horizon"] = horizon_override
    return cfg


def default_cfg():
    return E.normalize_config(E.DEFAULT_CONFIG)


# ---------------------------------------------------------------------------
# 默认示例的端到端叙事（也是网页自测的基准断言）
# ---------------------------------------------------------------------------

def test_default_initial_plan_signature():
    cfg = default_cfg()
    plan = E.plan_initial(cfg)

    assert plan["stats"]["total_records"] == 10
    assert plan["stats"]["on_time"] == 9
    assert plan["stats"]["overdue_count"] == 1
    assert [o["id"] for o in plan["overdue"]] == ["R8"]
    assert len(plan["joins"]) == 1
    j = plan["joins"][0]
    assert (j["id"], j["start"], j["assoc_start"], j["end"], j["target"]) == (
        "J1", 12, 14, 17, "ap2"
    )
    # 时间线覆盖 0..60 共 61 行，且逐秒对齐
    assert len(plan["rows"]) == 61
    assert [r["t"] for r in plan["rows"]] == list(range(61))
    # 关键送达时刻
    at = {d["id"]: d["delivered_at"] for d in plan["delivered"]}
    assert at == {
        "R1": 0, "R2": 1, "R3": 2, "R4": 4, "R5": 6, "R6": 9,
        "R7": 11, "R9": 17, "R10": 18,
    }
    # R9 在期限 18 的最后窗口前送达（余量 1s）
    r9 = next(d for d in plan["delivered"] if d["id"] == "R9")
    assert r9["delivered_at"] <= r9["deadline"] == 18


def test_default_failure_reschedule_signature():
    cfg = default_cfg()
    plan = E.plan_initial(cfg)
    rs = E.reschedule_at(cfg, plan["joins"], "J1")

    assert rs["mode"] == "rescheduled"
    assert rs["failure"]["t"] == 14
    assert rs["stats"]["preserved_count"] == 7
    assert [d["id"] for d in rs["preserved"]] == [
        "R1", "R2", "R3", "R4", "R5", "R6", "R7"
    ]
    # 保留记录的送达时刻与初排完全一致
    initial_at = {d["id"]: d["delivered_at"] for d in plan["delivered"]}
    for d in rs["preserved"]:
        assert d["delivered_at"] == initial_at[d["id"]]

    assert rs["stats"]["on_time"] == 8
    assert rs["stats"]["overdue_count"] == 2
    assert [o["id"] for o in rs["overdue"]] == ["R8", "R9"]

    final_at = {d["id"]: d["delivered_at"] for d in rs["delivered"]}
    assert final_at["R10"] == 19  # 续排重连完成于 19s 并发单
    assert "R8" not in final_at and "R9" not in final_at

    # 合并时间线仍是 61 行；失败时刻行带 failure 标记
    assert len(rs["rows"]) == 61
    fail_rows = [r for r in rs["rows"] if r["failure"]]
    assert len(fail_rows) == 1 and fail_rows[0]["t"] == 14
    # 前缀（t<14）与初排逐行一致
    for a, b in zip(plan["rows"][:14], rs["rows"][:14]):
        assert a["kind"] == b["kind"] and a["action"] == b["action"]


def test_reschedule_unknown_assoc_raises():
    cfg = default_cfg()
    plan = E.plan_initial(cfg)
    with pytest.raises(E.ConfigError):
        E.reschedule_at(cfg, plan["joins"], "NOPE")


# ---------------------------------------------------------------------------
# 基础语义
# ---------------------------------------------------------------------------

def test_ap_window_inclusive():
    cfg = cfg_from({
        "scan_sec": 1, "assoc_sec": 1, "initial_ap": "ap1",
        "aps": [
            {"id": "ap1", "name": "A", "start": 2, "end": 4},
            {"id": "ap2", "name": "B", "start": 0, "end": 60},
        ],
        "records": [],
    })
    assert E.ap_available(cfg, "ap1", 2) and E.ap_available(cfg, "ap1", 4)
    assert not E.ap_available(cfg, "ap1", 1) and not E.ap_available(cfg, "ap1", 5)
    assert not E.ap_available(cfg, None, 0)


def test_deadline_boundary_and_one_send_per_second():
    # 同一秒到达两笔、期限都很宽：每秒只能发一笔，第二笔在下一秒。
    # R3 在 t=1 扫码且期限=1（最后机会就是 t=1），但 t=1 队列头是更早扫码的 R2，
    # 按“最早一笔待发”规则先发给 R2；R3 到 t=2 已逾期，不再补发。
    cfg = cfg_from({
        "scan_sec": 1, "assoc_sec": 1, "initial_ap": "ap1",
        "aps": [
            {"id": "ap1", "name": "A", "start": 0, "end": 60},
            {"id": "ap2", "name": "B", "start": 0, "end": 60},
        ],
        "records": [
            {"id": "R1", "scan_time": 0, "deadline": 5},
            {"id": "R2", "scan_time": 0, "deadline": 5},
            {"id": "R3", "scan_time": 1, "deadline": 1},
        ],
    })
    res = E.simulate(cfg, [])
    at = {d["id"]: d["delivered_at"] for d in res["delivered"]}
    assert at == {"R1": 0, "R2": 1}
    assert [o["id"] for o in res["overdue"]] == ["R3"]
    assert all(d["on_time"] for d in res["delivered"])


def test_overdue_record_is_skipped_for_later_earlier_record():
    # R1 早扫码但期限极短会逾期；R2 晚扫码期限宽。规则要求发“最早尚未逾期”，
    # 因此 R1 被剔除后应发 R2，而不是补发 R1。
    cfg = cfg_from({
        "scan_sec": 1, "assoc_sec": 1, "initial_ap": "ap1",
        "aps": [
            {"id": "ap1", "name": "A", "start": 0, "end": 60},
            {"id": "ap2", "name": "B", "start": 0, "end": 60},
        ],
        "records": [
            {"id": "R1", "scan_time": 0, "deadline": 0},  # 仅 t=0 可发；t=0 队列只有 R1 → 会发
            {"id": "R2", "scan_time": 2, "deadline": 10},
        ],
    })
    res = E.simulate(cfg, [])
    assert [(d["id"], d["delivered_at"]) for d in res["delivered"]] == [("R1", 0), ("R2", 2)]

    cfg2 = cfg_from({
        "scan_sec": 1, "assoc_sec": 1, "initial_ap": "ap1",
        "aps": [
            {"id": "ap1", "name": "A", "start": 0, "end": 0},  # t=0 后不可用
            {"id": "ap2", "name": "B", "start": 0, "end": 60},
        ],
        "records": [
            {"id": "R1", "scan_time": 0, "deadline": 1},  # t=0 AP1 可用但……t0 发 R1？会发
            {"id": "R2", "scan_time": 1, "deadline": 1},  # t=1 AP1 不可用 → R2 逾期
        ],
    })
    res2 = E.simulate(cfg2, [])
    assert [d["id"] for d in res2["delivered"]] == ["R1"]
    assert [o["id"] for o in res2["overdue"]] == ["R2"]


def test_join_pauses_dispatch_and_requires_target_available_at_end():
    cfg = cfg_from({
        "scan_sec": 2, "assoc_sec": 2, "initial_ap": "ap1",
        "aps": [
            {"id": "ap1", "name": "A", "start": 0, "end": 60},
            {"id": "ap2", "name": "B", "start": 10, "end": 60},
        ],
        # 记录在 t=12 才扫码，避免接入前在 AP1 上被发掉
        "records": [{"id": "R1", "scan_time": 12, "deadline": 60}],
    })
    # s=0 → c=4；AP2 在 t=4 不可用（10 才开始）→ 接通失败，保持断开
    res = E.simulate(cfg, [{"id": "J1", "start": 0, "target": "ap2"}])
    assert res["connect_events"][0] == {"t": 4, "join_id": "J1", "target": "ap2",
                                       "ap_name": "B", "ok": False}
    assert res["delivered"] == []  # 全程未接通 AP2；t=12 记录到达时仍断开
    # 接入期间 t=0..3 行为是扫描/关联，没有发单
    kinds = {r["t"]: r["kind"] for r in res["rows"][:5]}
    assert kinds == {0: "scan", 1: "scan", 2: "assoc", 3: "assoc", 4: "idle"}

    # s=8 → c=12，AP2 可用 → t=12 接通并当秒发单（记录恰在 t=12 扫码到达）
    res2 = E.simulate(cfg, [{"id": "J1", "start": 8, "target": "ap2"}])
    assert res2["connect_events"][0]["ok"] is True
    assert [(d["id"], d["delivered_at"]) for d in res2["delivered"]] == [("R1", 12)]


def test_overlapping_joins_rejected():
    cfg = default_cfg()
    with pytest.raises(E.ConfigError):
        E.simulate(cfg, [
            {"id": "J1", "start": 0, "target": "ap1"},
            {"id": "J2", "start": 2, "target": "ap2"},
        ])


@pytest.mark.parametrize("raw,message", [
    ({"scan_sec": 99, "assoc_sec": 1, "aps": [], "records": []}, "扫描耗时"),
    ({"scan_sec": 2, "assoc_sec": 1, "aps": [{"id": "a", "start": 0, "end": 1}], "records": []}, "两个接入点"),
    ({"scan_sec": 2, "assoc_sec": 1, "initial_ap": "zzz",
      "aps": [{"id": "a", "start": 0, "end": 1}, {"id": "b", "start": 0, "end": 1}], "records": []}, "初始接入点"),
    ({"scan_sec": 2, "assoc_sec": 1,
      "aps": [{"id": "a", "start": 5, "end": 1}, {"id": "b", "start": 0, "end": 1}], "records": []}, "晚于结束"),
    ({"scan_sec": 2, "assoc_sec": 60,
      "aps": [{"id": "a", "start": 0, "end": 1}, {"id": "b", "start": 0, "end": 1}], "records": []}, "不能超过"),
    ({"scan_sec": 2, "assoc_sec": 1,
      "aps": [{"id": "a", "start": 0, "end": 1}, {"id": "a", "start": 0, "end": 1}], "records": []}, "id 重复"),
])
def test_invalid_config(raw, message):
    with pytest.raises(E.ConfigError, match=message):
        E.normalize_config(raw)


# ---------------------------------------------------------------------------
# 最优性：与独立的无记忆暴力 DFS 对拍（小规模随机配置）
# ---------------------------------------------------------------------------

def _brute_force_max(cfg):
    """独立编写的穷举 oracle：逐秒分支，枚举所有换点时刻/目标，返回最大按时数。"""
    H = cfg["horizon"]
    recs = cfg["records"]
    by_id = cfg["by_id"]
    dur = cfg["scan_sec"] + cfg["assoc_sec"]
    aps = cfg["aps"]

    def available(apid, t):
        return any(ws <= t <= we for ws, we in cfg["ap_by_id"][apid]["windows"])

    def arrivals_expire(t, q):
        q = list(q)
        for r in recs:
            if r["scan_time"] == t and r["id"] not in q:
                q.append(r["id"])
        q.sort(key=lambda rid: by_id[rid]["order_key"])
        return tuple(rid for rid in q if by_id[rid]["deadline"] >= t)

    best = 0

    def dfs(t, conn, q, score):
        nonlocal best
        if t > H:
            best = max(best, score)
            return
        qt = arrivals_expire(t, q)
        # 本秒按既定策略正常服务（能发则发最早一笔）
        if conn is not None and available(conn, t) and qt:
            dfs(t + 1, conn, qt[1:], score + 1)
        else:
            dfs(t + 1, conn, qt, score)
        # 本秒开始一次接入
        for ap in aps:
            c = t + dur
            if c > H:
                continue
            qb = qt
            for k in range(t + 1, c):
                qb = arrivals_expire(k, qb)
            nc = ap["id"] if available(ap["id"], c) else None
            dfs(c, nc, qb, score)

    dfs(0, cfg["initial_ap"], (), 0)
    return best


def test_dp_matches_brute_force_random_small():
    rng = random.Random(42)
    for case in range(250):
        H = rng.choice([6, 8, 10])
        a = rng.choice([1, 2])
        b = rng.choice([1, 2])
        aps = []
        for i in range(2):
            ws = rng.randint(0, H)
            we = rng.randint(ws, H)
            aps.append({"id": f"ap{i+1}", "name": f"AP{i+1}", "start": ws, "end": we})
        n = rng.randint(0, 6)
        records = []
        for i in range(n):
            records.append({
                "id": f"R{i+1}",
                "scan_time": rng.randint(0, H),
                "deadline": rng.randint(0, H),
            })
        raw = {
            "scan_sec": a, "assoc_sec": b,
            "initial_ap": rng.choice(["ap1", "ap2"]),
            "aps": aps, "records": records,
        }
        cfg = E.normalize_config(raw)
        cfg["horizon"] = H  # 小规模对拍
        # 与暴力 oracle 一致：初排从初始 AP 已连接状态起步
        dp_score = E.optimize(cfg, conn0=cfg["initial_ap"])["score"][0]
        brute = _brute_force_max(cfg)
        assert dp_score == brute, f"case {case}: dp={dp_score} brute={brute} raw={raw}"


def test_reschedule_suffix_is_optimal_from_cut():
    """失败续排的后缀最优值应等于从 f 出发的 DP 最优值（且结果笔数一致）。"""
    cfg = default_cfg()
    plan = E.plan_initial(cfg)
    f = 14
    locked = {"R1", "R2", "R3", "R4", "R5", "R6", "R7"}
    q0 = tuple(sorted(
        (r["id"] for r in cfg["records"] if r["id"] not in locked and r["scan_time"] < f),
        key=lambda rid: cfg["by_id"][rid]["order_key"],
    ))
    opt = E.optimize(cfg, t0=f, conn0=None, q0=q0)
    rs = E.reschedule_at(cfg, plan["joins"], "J1")
    suffix_delivered = rs["stats"]["rescheduled_on_time"]
    assert suffix_delivered == opt["score"][0] == 1
