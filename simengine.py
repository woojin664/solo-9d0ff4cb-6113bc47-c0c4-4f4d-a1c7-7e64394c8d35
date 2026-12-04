"""冷库门 Wi-Fi 换接入点演练 —— 离散秒级调度引擎（纯 Python，无 Web 依赖）。

时间与动作语义（与前端页面、API 文档保持一致）
------------------------------------------------
* 演练时长固定 HORIZON = 60 秒；时间均为整数秒 ``t ∈ [0, 60]``，
  ``t`` 表示从演练开始经过的整数秒时刻（边界）。时间线按 ``t=0..60`` 逐秒成行，
  其中 ``t=0..59`` 的行对应该秒内安排的动作，``t=60`` 为演练结束边界，
  该时刻仍可记录一笔送达。
* 每个接入点（AP）的可用时段是若干个闭区间整数秒 ``[start, end]``：
  ``t`` 时刻可用当且仅当存在区间满足 ``start <= t <= end``。
* 每笔扫码记录在 ``scan_time`` 时刻进入待发队列；``t`` 时刻可发送要求
  ``scan_time <= t`` 且 ``deadline >= t``；送达时刻就是发送时刻 ``t``，
  ``t <= deadline`` 记为按时送达。
* 接入序列（换点/重连）从 ``s`` 开始：先“扫描目标” ``scan_sec`` 秒
  （占用行 ``s .. s+scan_sec-1``），再“紧接着关联” ``assoc_sec`` 秒
  （占用行 ``s+scan_sec .. s+scan_sec+assoc_sec-1``），完成时刻
  ``c = s + scan_sec + assoc_sec``。只有目标 AP 在 ``c`` 仍可用才接通，
  接通后最早在 ``c`` 时刻发单；整个接入序列期间暂停发单。
* 已连接的 AP 在 ``t`` 可用时，``t`` 时刻至多发一笔；只能发送队列中
  “最早（按扫码时刻、输入序号）且尚未逾期”的一笔。逾期记录不补发，
  计入逾期清单。

优化目标：在 60 秒内选择所有接入序列的开始时刻与目标 AP（两个 AP 任选），
使按时送达笔数最多；并列时优先换点次数少、接入占用秒数少、送达时刻更早。
求解使用带记忆化的时间步动态规划（状态 ``(t, 当前连接, 待发队列元组)``），
小规模下可用独立暴力枚举核对最优性（见 tests/test_engine.py）。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Iterable

HORIZON = 60
MAX_RECORDS = 100
MAX_TIME = 60


class ConfigError(ValueError):
    """输入配置不合法。"""


# ---------------------------------------------------------------------------
# 默认示例数据（页面“恢复示例”与 /api/defaults 使用）
# ---------------------------------------------------------------------------

DEFAULT_CONFIG: dict[str, Any] = {
    # 示例叙事：盘点枪在 t=0 起挂在门内 AP-A（可用到第 12 秒），
    # 门外 AP-B 第 14 秒起可用；扫描 2s + 关联 3s。
    # 高峰记录的期限卡在换点缝隙两侧：最优初排仍会有 R8 逾期；
    # 若在 J1 关联开始（第 14s）注入失败并重排，临界的 R9 也会逾期。
    "scan_sec": 2,
    "assoc_sec": 3,
    "initial_ap": "ap1",
    "aps": [
        {"id": "ap1", "name": "冷库门内侧 AP-A", "start": 0, "end": 12},
        {"id": "ap2", "name": "冷库门外侧 AP-B", "start": 14, "end": 60},
    ],
    "records": [
        {"id": "R1", "scan_time": 0, "deadline": 4},
        {"id": "R2", "scan_time": 1, "deadline": 5},
        {"id": "R3", "scan_time": 2, "deadline": 6},
        {"id": "R4", "scan_time": 4, "deadline": 8},
        {"id": "R5", "scan_time": 6, "deadline": 10},
        {"id": "R6", "scan_time": 9, "deadline": 12},
        {"id": "R7", "scan_time": 11, "deadline": 14},
        {"id": "R8", "scan_time": 13, "deadline": 16},
        {"id": "R9", "scan_time": 15, "deadline": 18},
        {"id": "R10", "scan_time": 18, "deadline": 24},
    ],
}


# ---------------------------------------------------------------------------
# 配置归一化与校验
# ---------------------------------------------------------------------------

def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _as_int(value: Any, field: str, lo: int, hi: int) -> int:
    if _is_int(value):
        iv = value
    elif isinstance(value, float) and value.is_integer():
        iv = int(value)
    elif isinstance(value, str) and value.strip() != "":
        try:
            iv = int(value.strip())
        except ValueError as exc:
            raise ConfigError(f"字段 {field} 必须是整数秒") from exc
    else:
        raise ConfigError(f"字段 {field} 必须是整数秒")
    if not (lo <= iv <= hi):
        raise ConfigError(f"字段 {field} 取值需在 {lo}..{hi} 秒之间，当前为 {iv}")
    return iv


def normalize_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    """把前端/API 传入的配置归一化为引擎内部结构；不合法抛 :class:`ConfigError`。"""
    if not isinstance(raw, dict):
        raise ConfigError("请求体必须是 JSON 对象")

    scan_sec = _as_int(raw.get("scan_sec"), "扫描耗时 scan_sec", 1, HORIZON)
    assoc_sec = _as_int(raw.get("assoc_sec"), "关联耗时 assoc_sec", 1, HORIZON)
    if scan_sec + assoc_sec > HORIZON:
        raise ConfigError(
            f"扫描 {scan_sec}s + 关联 {assoc_sec}s = {scan_sec + assoc_sec}s，"
            f"不能超过演练时长 {HORIZON} 秒"
        )

    raw_aps = raw.get("aps")
    if not isinstance(raw_aps, list) or len(raw_aps) != 2:
        raise ConfigError("必须恰好填写两个接入点 aps（数组长度为 2）")

    aps: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, ap in enumerate(raw_aps):
        if not isinstance(ap, dict):
            raise ConfigError(f"第 {idx + 1} 个接入点格式不正确")
        ap_id = str(ap.get("id") or f"ap{idx + 1}").strip()
        if not ap_id:
            raise ConfigError(f"第 {idx + 1} 个接入点缺少 id")
        if ap_id in seen_ids:
            raise ConfigError(f"接入点 id 重复：{ap_id}")
        seen_ids.add(ap_id)
        name = str(ap.get("name") or ap_id).strip()

        windows: list[tuple[int, int]] = []
        raw_windows = ap.get("windows")
        if isinstance(raw_windows, list) and raw_windows:
            for w_idx, win in enumerate(raw_windows):
                if not isinstance(win, (list, tuple)) or len(win) != 2:
                    raise ConfigError(f"接入点 {ap_id} 的第 {w_idx + 1} 个时段应为 [开始, 结束]")
                ws = _as_int(win[0], f"{ap_id} 时段开始", 0, HORIZON)
                we = _as_int(win[1], f"{ap_id} 时段结束", 0, HORIZON)
                if ws > we:
                    raise ConfigError(f"接入点 {ap_id} 时段开始 {ws} 晚于结束 {we}")
                windows.append((ws, we))
        else:
            ws = _as_int(ap.get("start"), f"接入点 {ap_id} 可用开始", 0, HORIZON)
            we = _as_int(ap.get("end"), f"接入点 {ap_id} 可用结束", 0, HORIZON)
            if ws > we:
                raise ConfigError(f"接入点 {ap_id} 可用开始 {ws} 晚于结束 {we}")
            windows.append((ws, we))
        windows.sort()
        aps.append({"id": ap_id, "name": name, "windows": windows})

    initial_ap = str(raw.get("initial_ap") or aps[0]["id"]).strip()
    if initial_ap not in seen_ids:
        raise ConfigError(f"初始接入点 {initial_ap} 不在两个接入点之中")

    raw_records = raw.get("records", [])
    if not isinstance(raw_records, list):
        raise ConfigError("扫码记录 records 必须是数组")
    if len(raw_records) > MAX_RECORDS:
        raise ConfigError(f"扫码记录最多 {MAX_RECORDS} 笔，当前 {len(raw_records)} 笔")

    records: list[dict[str, Any]] = []
    seen_record_ids: set[str] = set()
    for idx, rec in enumerate(raw_records):
        if not isinstance(rec, dict):
            raise ConfigError(f"第 {idx + 1} 笔扫码记录格式不正确")
        rid = str(rec.get("id") or f"R{idx + 1}").strip()
        if not rid:
            raise ConfigError(f"第 {idx + 1} 笔记录缺少编号")
        if rid in seen_record_ids:
            raise ConfigError(f"扫码记录编号重复：{rid}")
        seen_record_ids.add(rid)
        scan_time = _as_int(rec.get("scan_time"), f"记录 {rid} 扫码时刻", 0, HORIZON)
        deadline = _as_int(rec.get("deadline"), f"记录 {rid} 送达期限", 0, HORIZON)
        records.append(
            {
                "id": rid,
                "seq": idx,
                "scan_time": scan_time,
                "deadline": deadline,
                "order_key": (scan_time, idx),
            }
        )

    by_id = {r["id"]: r for r in records}
    return {
        "horizon": HORIZON,
        "scan_sec": scan_sec,
        "assoc_sec": assoc_sec,
        "initial_ap": initial_ap,
        "aps": aps,
        "ap_by_id": {a["id"]: a for a in aps},
        "records": records,
        "by_id": by_id,
    }


# ---------------------------------------------------------------------------
# 基础判定
# ---------------------------------------------------------------------------

def ap_available(cfg: dict[str, Any], ap_id: str | None, t: int) -> bool:
    if ap_id is None:
        return False
    ap = cfg["ap_by_id"].get(ap_id)
    if ap is None:
        return False
    return any(ws <= t <= we for ws, we in ap["windows"])


def record_order_key(cfg: dict[str, Any], rid: str) -> tuple[int, int]:
    return cfg["by_id"][rid]["order_key"]


def process_tick(
    cfg: dict[str, Any],
    t: int,
    q: tuple[str, ...] | list[str],
    exclude_ids: Iterable[str] = (),
) -> tuple[tuple[str, ...], list[str]]:
    """处理时刻 ``t`` 的扫码到达与逾期剔除。

    返回处理后的待发队列（按扫码时刻/序号排序）与本时刻新逾期的记录 id。
    队列中的记录在进入时已满足 ``deadline >= t``（逾期者被剔除）。
    """
    excluded = set(exclude_ids)
    q_list = [rid for rid in q if rid not in excluded]
    have = set(q_list)
    for rec in cfg["records"]:
        if rec["scan_time"] == t and rec["id"] not in have and rec["id"] not in excluded:
            q_list.append(rec["id"])
            have.add(rec["id"])
    q_list.sort(key=lambda rid: cfg["by_id"][rid]["order_key"])

    expired: list[str] = []
    kept: list[str] = []
    for rid in q_list:
        if cfg["by_id"][rid]["deadline"] < t:
            expired.append(rid)
        else:
            kept.append(rid)
    return tuple(kept), expired


def make_join(cfg: dict[str, Any], start: int, target: str, join_id: str | None = None) -> dict[str, Any]:
    scan_sec = cfg["scan_sec"]
    assoc_sec = cfg["assoc_sec"]
    return {
        "id": join_id,
        "start": start,
        "target": target,
        "scan_sec": scan_sec,
        "assoc_sec": assoc_sec,
        "scan_start": start,
        "assoc_start": start + scan_sec,
        "end": start + scan_sec + assoc_sec,
    }


def association_descriptor(cfg: dict[str, Any], j: dict[str, Any]) -> dict[str, Any]:
    ap = cfg["ap_by_id"].get(j["target"], {})
    return {
        "assoc_id": j["id"],
        "join_id": j["id"],
        "t": j["assoc_start"],
        "assoc_start": j["assoc_start"],
        "assoc_end": j["end"],
        "scan_start": j["start"],
        "join_end": j["end"],
        "target": j["target"],
        "ap_name": ap.get("name", j["target"]),
    }


# ---------------------------------------------------------------------------
# 最优安排：动态规划
# ---------------------------------------------------------------------------

# 价值向量（逐分量相加，字典序最大化）：
#   (按时送达数 G, -换点次数 J, -接入总秒数 B, -送达时刻之和 D)
# 主目标是 G；同分时少换点、少占用、早送达。
_ZERO_SCORE = (0, 0, 0, 0)


def _add_score(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2], a[3] + b[3])


def _option_candidates(
    cfg: dict[str, Any], t: int, conn: str | None, q: tuple[str, ...]
) -> list[dict[str, Any]]:
    """列出状态 ``(t, conn, q)`` 下本秒可做的全部选择。

    ``q`` 是 ``t`` 时刻处理前的队列（只含扫码时刻 < t 的记录）；本函数先做
    到达/逾期处理，再产出选项。每个选项携带价值增量与转移后的状态。
    """
    H = cfg["horizon"]
    qt, _expired = process_tick(cfg, t, q)
    options: list[dict[str, Any]] = []

    # 选项 1：本秒正常服务（能发则按规则发最早一笔；否则空等）
    if conn is not None and ap_available(cfg, conn, t) and qt:
        rid = qt[0]
        q_next = qt[1:]
        options.append(
            {
                "add": (1, 0, 0, -t),
                "move": {"type": "send", "t": t, "rid": rid},
                "next_t": t + 1,
                "next_conn": conn,
                "next_q": q_next,
            }
        )
    else:
        if conn is None:
            reason = "disconnected"
        elif not ap_available(cfg, conn, t):
            reason = "ap_unavailable"
        else:
            reason = "no_pending"
        options.append(
            {
                "add": _ZERO_SCORE,
                "move": {"type": "wait", "t": t, "reason": reason},
                "next_t": t + 1,
                "next_conn": conn,
                "next_q": qt,
            }
        )

    # 选项 2：本秒开始一次接入（先扫描后关联，连续占用 dur 秒，结束时判定接通）
    dur = cfg["scan_sec"] + cfg["assoc_sec"]
    for ap in cfg["aps"]:
        c = t + dur
        if c > H:
            continue
        q_busy = qt
        # 接入进行的其余秒只发生扫码到达/逾期剔除，不发单
        for k in range(t + 1, c):
            q_busy, _ = process_tick(cfg, k, q_busy)
        new_conn = ap["id"] if ap_available(cfg, ap["id"], c) else None
        options.append(
            {
                "add": (0, -1, -dur, 0),
                "move": {"type": "join", "start": t, "target": ap["id"], "end": c},
                "next_t": c,
                "next_conn": new_conn,
                "next_q": q_busy,
            }
        )
    return options


def optimize(
    cfg: dict[str, Any],
    t0: int = 0,
    conn0: str | None = None,
    q0: tuple[str, ...] = (),
) -> dict[str, Any]:
    """求从 ``t0`` 时刻、连接状态 ``conn0``、队列 ``q0`` 出发的最优接入安排。

    返回 ``{"joins": [原始 join dict...], "score": 最优价值向量, "states": 缓存状态数}``。
    """
    H = cfg["horizon"]

    @lru_cache(maxsize=None)
    def dp(t: int, conn: str | None, q: tuple[str, ...]) -> tuple[int, int, int, int]:
        if t > H:
            return _ZERO_SCORE
        best: tuple[int, int, int, int] | None = None
        for opt in _option_candidates(cfg, t, conn, q):
            sub = dp(opt["next_t"], opt["next_conn"], opt["next_q"])
            cand = _add_score(opt["add"], sub)
            if best is None or cand > best:
                best = cand
        assert best is not None
        return best

    best_score = dp(t0, conn0, tuple(q0))

    # 按与 dp 相同的选项顺序重构；平分时取第一个（服务优先 → 尽量晚换点）。
    joins: list[dict[str, Any]] = []
    t, conn, q = t0, conn0, tuple(q0)
    guard = 0
    while t <= H:
        guard += 1
        if guard > H + 5:  # 防御性：理论上每次转移时间都前进
            raise RuntimeError("调度重构出现时间未前进")
        target = dp(t, conn, q)
        chosen = None
        for opt in _option_candidates(cfg, t, conn, q):
            sub = dp(opt["next_t"], opt["next_conn"], opt["next_q"])
            if _add_score(opt["add"], sub) == target:
                chosen = opt
                break
        if chosen is None:  # 理论不可达
            raise RuntimeError("无法重构最优调度")
        move = chosen["move"]
        if move["type"] == "join":
            joins.append(
                make_join(cfg, move["start"], move["target"])
            )
        t, conn, q = chosen["next_t"], chosen["next_conn"], chosen["next_q"]

    return {"joins": joins, "score": best_score, "states": dp.cache_info().currsize}


# ---------------------------------------------------------------------------
# 确定性逐秒仿真（产出时间线 / 送达 / 逾期）
# ---------------------------------------------------------------------------

def _overdue_entry(rec: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "id": rec["id"],
        "scan_time": rec["scan_time"],
        "deadline": rec["deadline"],
        "overdue_at": rec["deadline"] + 1,
        "reason": reason,
    }


def simulate(
    cfg: dict[str, Any],
    joins: list[dict[str, Any]],
    conn0: str | None | str = "initial",
    start_t: int = 0,
    q0: Iterable[str] = (),
    exclude_ids: Iterable[str] = (),
) -> dict[str, Any]:
    """按给定接入序列逐秒仿真，返回完整时间线与记录结局。

    ``conn0="initial"`` 表示演练开始时已连接配置中的初始 AP；也可显式给 AP id
    或 ``None``（断线）。``start_t`` 用于失败续排：从该时刻开始仿真，
    ``q0`` 为该时刻处理前已扫码待发的记录。
    """
    H = cfg["horizon"]
    aps = cfg["ap_by_id"]
    excluded = set(exclude_ids)

    # 归一化 join（id 缺省按序号补），按开始时间排序并做基本检查
    jlist: list[dict[str, Any]] = []
    for idx, j in enumerate(joins):
        if not isinstance(j, dict):
            raise ConfigError("接入序列必须是对象数组")
        s = _as_int(j.get("start"), "接入开始时刻", 0, H)
        target = str(j.get("target") or "")
        if target not in aps:
            raise ConfigError(f"接入目标 AP 不存在：{target!r}")
        jj = make_join(cfg, s, target, str(j.get("id") or f"J{idx + 1}"))
        jlist.append(jj)
    jlist.sort(key=lambda x: (x["start"], x["end"]))
    prev_end = -1
    for j in jlist:
        if j["start"] < prev_end:
            raise ConfigError(
                f"接入序列时间重叠：{j['id']} 开始 {j['start']}s 早于上一序列结束 {prev_end}s"
            )
        prev_end = j["end"]

    cover: dict[int, dict[str, Any]] = {}
    for j in jlist:
        for t in range(j["start"], min(j["end"], H + 1)):
            cover[t] = j
    completions: dict[int, list[dict[str, Any]]] = {}
    for j in jlist:
        if j["end"] <= H:
            completions.setdefault(j["end"], []).append(j)

    if conn0 == "initial":
        conn: str | None = cfg["initial_ap"]
    else:
        conn = conn0  # type: ignore[assignment]
        if conn is not None and conn not in aps:
            raise ConfigError(f"初始连接 AP 不存在：{conn!r}")

    q: tuple[str, ...] = tuple(rid for rid in q0 if rid not in excluded)
    rows: list[dict[str, Any]] = []
    delivered: list[dict[str, Any]] = []
    overdue: list[dict[str, Any]] = []
    overdue_ids: set[str] = set()
    connect_events: list[dict[str, Any]] = []

    def add_overdue(rid: str, reason: str) -> None:
        if rid in overdue_ids:
            return
        overdue_ids.add(rid)
        overdue.append(_overdue_entry(cfg["by_id"][rid], reason))

    for t in range(start_t, H + 1):
        q, expired_now = process_tick(cfg, t, q, exclude_ids=excluded)
        for rid in expired_now:
            add_overdue(rid, "deadline_passed")

        # 该时刻恰好完成的接入序列：结束时判定目标是否可用
        completion_info = None
        for jc in completions.get(t, []):
            ok = ap_available(cfg, jc["target"], t)
            conn = jc["target"] if ok else None
            event = {
                "t": t,
                "join_id": jc["id"],
                "target": jc["target"],
                "ap_name": aps[jc["target"]]["name"],
                "ok": ok,
            }
            connect_events.append(event)
            if completion_info is None:
                completion_info = event

        row: dict[str, Any] = {
            "t": t,
            "kind": "idle",
            "action": "",
            "reason": None,
            "ap_id": None,
            "ap_name": None,
            "join_id": None,
            "assoc_id": None,
            "assoc_start": None,
            "assoc_end": None,
            "record_id": None,
            "delivery": None,
            "conn_ap_id": conn,
            "completion": completion_info,
            "failure": None,
        }

        j = cover.get(t)
        if j is not None:
            ap = aps[j["target"]]
            row["join_id"] = j["id"]
            row["ap_id"] = j["target"]
            row["ap_name"] = ap["name"]
            row["assoc_start"] = j["assoc_start"]
            row["assoc_end"] = j["end"]
            if t < j["assoc_start"]:
                row["kind"] = "scan"
                row["action"] = f"扫描目标 · {ap['name']}"
            else:
                row["kind"] = "assoc"
                row["action"] = f"关联 · {ap['name']}"
                row["assoc_id"] = j["id"]  # 关联行可点选模拟失败
        elif conn is not None and ap_available(cfg, conn, t) and q:
            rid = q[0]
            q = q[1:]
            rec = cfg["by_id"][rid]
            delivery = {
                "id": rid,
                "scan_time": rec["scan_time"],
                "deadline": rec["deadline"],
                "delivered_at": t,
                "on_time": t <= rec["deadline"],
            }
            delivered.append(delivery)
            row["kind"] = "send"
            row["record_id"] = rid
            row["delivery"] = delivery
            row["ap_id"] = conn
            row["ap_name"] = aps[conn]["name"]
            row["action"] = f"发单 {rid}"
        else:
            row["kind"] = "idle"
            if conn is None:
                row["reason"] = "disconnected"
                row["action"] = "未连接 · 暂停发单"
            elif not ap_available(cfg, conn, t):
                row["reason"] = "ap_unavailable"
                row["ap_id"] = conn
                row["ap_name"] = aps[conn]["name"]
                row["action"] = f"{aps[conn]['name']} 不在可用时段"
            elif not q:
                row["reason"] = "no_pending"
                row["action"] = "无待发扫码记录"
            else:
                row["reason"] = "waiting"
                row["action"] = "等待下一秒"

        rows.append(row)

    # 演练结束仍在队列里的记录：期限均 <= 60（校验保证），视为逾期未送达
    for rid in q:
        add_overdue(rid, "not_delivered_by_horizon")

    delivered.sort(key=lambda d: (d["delivered_at"], cfg["by_id"][d["id"]]["seq"]))
    overdue.sort(key=lambda o: (o["deadline"], o["scan_time"], o["id"]))

    switches = len(jlist)
    connect_seconds = sum(j["end"] - j["start"] for j in jlist)
    stats = {
        "total_records": len(cfg["records"]),
        "on_time": len(delivered),
        "overdue_count": len(overdue),
        "switches": switches,
        "connect_seconds": connect_seconds,
        "horizon": H,
    }
    associations = [association_descriptor(cfg, j) for j in jlist]
    return {
        "rows": rows,
        "delivered": delivered,
        "overdue": overdue,
        "joins": jlist,
        "associations": associations,
        "connect_events": connect_events,
        "stats": stats,
    }


# ---------------------------------------------------------------------------
# 初排：从初始 AP 已连接状态求全局最优
# ---------------------------------------------------------------------------

def plan_initial(cfg: dict[str, Any]) -> dict[str, Any]:
    opt = optimize(cfg, t0=0, conn0=cfg["initial_ap"], q0=())
    joins = [dict(j, id=f"J{i + 1}") for i, j in enumerate(opt["joins"])]
    result = simulate(cfg, joins, conn0="initial")
    result["search"] = {
        "dp_states": opt["states"],
        "optimal_on_time": opt["score"][0],
        "objective": {
            "on_time": opt["score"][0],
            "join_penalty": -opt["score"][1],
            "connect_seconds": -opt["score"][2],
            "delivery_time_sum": -opt["score"][3],
        },
    }
    return result


# ---------------------------------------------------------------------------
# 失败续排：点选某次关联 → 该关联开始时刻断线 → 保留此前送达 → 重排余下
# ---------------------------------------------------------------------------

def reschedule_at(
    cfg: dict[str, Any],
    joins: list[dict[str, Any]],
    assoc_id: str,
) -> dict[str, Any]:
    """对当前计划中的某次关联注入失败，并从失败时刻重排剩余记录。

    失败时刻取被点选关联块的第一秒（``assoc_start``）：此时扫描目标已完成、
    关联刚开始即失败，扫码枪与原 AP 的链路同时断开。
    """
    if not isinstance(assoc_id, str) or not assoc_id:
        raise ConfigError("缺少要模拟失败的关联 id（assoc_id）")

    base = simulate(cfg, joins, conn0="initial")
    clicked = next((j for j in base["joins"] if j["id"] == assoc_id), None)
    if clicked is None:
        available_ids = [j["id"] for j in base["joins"]]
        raise ConfigError(f"当前时间线中找不到关联 {assoc_id!r}；可选：{available_ids}")

    f = clicked["assoc_start"]
    target_ap = cfg["ap_by_id"][clicked["target"]]
    failure = {
        "assoc_id": clicked["id"],
        "join_id": clicked["id"],
        "t": f,
        "target": clicked["target"],
        "ap_name": target_ap["name"],
        "scan_start": clicked["start"],
        "assoc_start": clicked["assoc_start"],
        "original_end": clicked["end"],
        "message": f"关联 {clicked['id']}（{target_ap['name']}）在第 {f}s 失败，扫码枪断开连接",
    }

    # 保留失败时刻之前已送达的记录与送达时刻（失败秒本身属于关联占用，不会有发单）
    preserved = [d for d in base["delivered"] if d["delivered_at"] < f]
    locked_ids = {d["id"] for d in preserved}

    # 续排初始队列：失败时刻之前已扫码、且未被保留的记录；t=f 的扫码由仿真入口处理
    q0 = tuple(
        sorted(
            (
                r["id"]
                for r in cfg["records"]
                if r["id"] not in locked_ids and r["scan_time"] < f
            ),
            key=lambda rid: cfg["by_id"][rid]["order_key"],
        )
    )

    opt = optimize(cfg, t0=f, conn0=None, q0=q0)
    suffix_joins = [
        dict(j, id=f"RS{i + 1}") for i, j in enumerate(opt["joins"])
    ]
    suffix = simulate(
        cfg,
        suffix_joins,
        conn0=None,
        start_t=f,
        q0=q0,
        exclude_ids=locked_ids,
    )
    if suffix["rows"]:
        suffix["rows"][0]["failure"] = failure

    prefix_rows = [row for row in base["rows"] if row["t"] < f]
    merged_rows = prefix_rows + suffix["rows"]

    delivered = preserved + suffix["delivered"]
    delivered.sort(key=lambda d: (d["delivered_at"], cfg["by_id"][d["id"]]["seq"]))
    overdue = suffix["overdue"]  # 已排除保留记录；覆盖其余全部记录的结局

    # 合并后的有效接入序列：失败前已完成的旧序列保留 id，续排序列使用 RS* 新 id
    kept_joins = [
        j for j in base["joins"]
        if j["end"] <= f and j["id"] != clicked["id"]
    ]
    effective_joins = kept_joins + suffix["joins"]
    associations = [association_descriptor(cfg, j) for j in effective_joins]

    stats = {
        "total_records": len(cfg["records"]),
        "on_time": len(delivered),
        "overdue_count": len(overdue),
        "preserved_count": len(preserved),
        "rescheduled_on_time": len(suffix["delivered"]),
        "switches": len(effective_joins),
        "connect_seconds": sum(j["end"] - j["start"] for j in effective_joins),
        "failure_t": f,
        "horizon": HORIZON,
    }

    return {
        "mode": "rescheduled",
        "failure": failure,
        "preserved": preserved,
        "rows": merged_rows,
        "delivered": delivered,
        "overdue": overdue,
        "joins": effective_joins,
        "associations": associations,
        "connect_events": base["connect_events"] + suffix["connect_events"],
        "stats": stats,
        "search": {
            "suffix_dp_states": opt["states"],
            "suffix_optimal_on_time": opt["score"][0],
        },
    }
