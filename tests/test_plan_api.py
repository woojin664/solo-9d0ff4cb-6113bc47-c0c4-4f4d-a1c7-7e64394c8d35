"""计划编号薄请求的 API 契约测试：

* /api/plan 保存输入+接入序列并返回固定长度 plan_id；
* /api/reschedule 新版只传 {plan_id, assoc_id} 即可续算，结果与旧版完整请求一致；
* 两个页面（两个编号）即使都点 J1 也各自按自己的初排续算（含不同配置隔离）；
* 编号过期/不存在返回 ok=false + code + “重新初排”提示；
* 初排保存失败返回 500 并说明原因；旧版完整请求继续可用；
* 健康检查暴露存储目录与 TTL。
"""
import copy
import re

import pytest

from app import create_app
from plan_store import PlanStore
import simengine as E

HEX16 = re.compile(r"^[0-9a-f]{16}$")


@pytest.fixture()
def store(tmp_path):
    return PlanStore(tmp_path / "plans", ttl_seconds=900)


@pytest.fixture()
def client(store):
    app = create_app(store=store)
    app.testing = True
    with app.test_client() as c:
        yield c


def _other_config():
    """与默认示例不同的第二页配置：扫描/关联更短，J1 节奏不同。"""
    cfg = copy.deepcopy(E.DEFAULT_CONFIG)
    cfg["scan_sec"] = 1
    cfg["assoc_sec"] = 1
    return cfg


def test_plan_response_contains_fixed_length_plan_id(client):
    resp = client.post("/api/plan", json=E.DEFAULT_CONFIG)
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    pid = data["plan_id"]
    assert isinstance(pid, str) and HEX16.match(pid) and len(pid) == 16
    # 等价键名同时下发，兼容不同调用方
    assert data["plan_no"] == pid and data["plan_code"] == pid and data["planId"] == pid
    assert data["ttl_seconds"] == 900
    assert data["expires_at"] - data["created_at"] == pytest.approx(900)
    # 初排结果本体不变
    assert data["stats"]["on_time"] == 9 and len(data["rows"]) == 61


def test_two_plan_ids_are_distinct_and_fixed_length(client):
    d1 = client.post("/api/plan", json=E.DEFAULT_CONFIG).get_json()
    d2 = client.post("/api/plan", json=E.DEFAULT_CONFIG).get_json()
    assert d1["plan_id"] != d2["plan_id"]
    assert len(d1["plan_id"]) == len(d2["plan_id"]) == 16


def test_token_reschedule_matches_legacy_full_request(client):
    plan = client.post("/api/plan", json=E.DEFAULT_CONFIG).get_json()
    pid = plan["plan_id"]

    # 新版薄请求：只有计划编号 + 关联号
    slim = client.post("/api/reschedule", json={"plan_id": pid, "assoc_id": "J1"})
    assert slim.status_code == 200
    rs = slim.get_json()
    assert rs["ok"] is True
    assert rs["plan_id"] == pid
    assert rs["mode"] == "rescheduled"
    assert rs["failure"]["t"] == 14
    assert rs["stats"]["preserved_count"] == 7
    assert [d["id"] for d in rs["preserved"]] == ["R1", "R2", "R3", "R4", "R5", "R6", "R7"]
    assert rs["stats"]["on_time"] == 8
    assert [o["id"] for o in rs["overdue"]] == ["R8", "R9"]
    assert len(rs["rows"]) == 61

    # 旧版完整请求结果必须与薄请求完全一致（同一初排上下文）
    legacy = client.post("/api/reschedule", json={
        "config": E.DEFAULT_CONFIG,
        "joins": plan["joins"],
        "assoc_id": "J1",
    }).get_json()
    assert legacy["stats"] == rs["stats"]
    assert [r["action"] for r in legacy["rows"]] == [r["action"] for r in rs["rows"]]


def test_alias_plan_keys_also_work(client):
    plan = client.post("/api/plan", json=E.DEFAULT_CONFIG).get_json()
    assert plan["plan_number"] == plan["plan_id"] and plan["id"] == plan["plan_id"]
    for key in ("plan_no", "plan_code", "planId", "plan_number", "id", "token"):
        resp = client.post("/api/reschedule", json={key: plan["plan_id"], "assoc_id": "J1"})
        assert resp.status_code == 200, key
        assert resp.get_json()["stats"]["on_time"] == 8


def test_two_pages_same_config_each_reschedules_own_plan(client, store):
    """两个页面都用默认示例自动初排 → 两个不同编号；两页都点 J1，各自得到正确续排。"""
    p1 = client.post("/api/plan", json=E.DEFAULT_CONFIG).get_json()
    p2 = client.post("/api/plan", json=E.DEFAULT_CONFIG).get_json()
    assert p1["plan_id"] != p2["plan_id"]

    r1 = client.post("/api/reschedule", json={"plan_id": p1["plan_id"], "assoc_id": "J1"})
    r2 = client.post("/api/reschedule", json={"plan_id": p2["plan_id"], "assoc_id": "J1"})
    assert r1.status_code == r2.status_code == 200
    j1, j2 = r1.get_json(), r2.get_json()
    assert j1["plan_id"] == p1["plan_id"] and j2["plan_id"] == p2["plan_id"]
    assert j1["stats"]["on_time"] == j2["stats"]["on_time"] == 8
    # 服务端确有两份独立文件
    assert set(store.list_plan_ids()) == {p1["plan_id"], p2["plan_id"]}


def test_two_pages_different_inputs_isolated_by_plan_id(client):
    """两页输入不同（连关联节奏都不同）：编号续排必须各按各的初排，绝不串号。"""
    cfg_b = _other_config()
    plan_a = client.post("/api/plan", json=E.DEFAULT_CONFIG).get_json()
    plan_b = client.post("/api/plan", json=cfg_b).get_json()

    rs_a = client.post("/api/reschedule",
                       json={"plan_id": plan_a["plan_id"], "assoc_id": "J1"}).get_json()
    rs_b = client.post("/api/reschedule",
                       json={"plan_id": plan_b["plan_id"], "assoc_id": "J1"}).get_json()

    # 与引擎直接按各自保存的上下文计算的结果逐项一致
    expect_a = E.reschedule_at(E.normalize_config(E.DEFAULT_CONFIG), plan_a["joins"], "J1")
    expect_b = E.reschedule_at(E.normalize_config(cfg_b), plan_b["joins"], "J1")
    assert rs_a["failure"]["t"] == expect_a["failure"]["t"] == 14
    assert rs_b["failure"]["t"] == expect_b["failure"]["t"]
    assert rs_b["stats"]["on_time"] == expect_b["stats"]["on_time"]
    assert [o["id"] for o in rs_b["overdue"]] == [o["id"] for o in expect_b["overdue"]]
    # 两份续排结果确实不同（否则本测试无法证明隔离）
    assert rs_a["failure"]["t"] != rs_b["failure"]["t"] or \
        rs_a["stats"]["on_time"] != rs_b["stats"]["on_time"] or \
        [o["id"] for o in rs_a["overdue"]] != [o["id"] for o in rs_b["overdue"]]


def test_expired_plan_returns_replan_prompt_and_allows_new_plan(tmp_path):
    now = [1000.0]
    store = PlanStore(tmp_path / "plans", ttl_seconds=10, clock=lambda: now[0])
    app = create_app(store=store)
    app.testing = True
    with app.test_client() as c:
        plan = c.post("/api/plan", json=E.DEFAULT_CONFIG).get_json()
        pid = plan["plan_id"]

        # 编号在有效期内可用
        ok = c.post("/api/reschedule", json={"plan_id": pid, "assoc_id": "J1"})
        assert ok.status_code == 200

        # 超过 15 分钟语义的短 TTL（测试用 10s）
        now[0] = 1000 + 11
        expired = c.post("/api/reschedule", json={"plan_id": pid, "assoc_id": "J1"})
        assert expired.status_code == 400
        body = expired.get_json()
        assert body["ok"] is False and body["code"] == "plan_expired"
        assert "重新" in body["error"] and "初排" in body["error"]
        # 过期文件已被清理
        assert store.list_plan_ids() == []

        # 重新初排可取得新编号并继续演练（空间复用）
        new_plan = c.post("/api/plan", json=E.DEFAULT_CONFIG).get_json()
        assert new_plan["ok"] and new_plan["plan_id"] != pid
        again = c.post("/api/reschedule",
                       json={"plan_id": new_plan["plan_id"], "assoc_id": "J1"})
        assert again.status_code == 200 and again.get_json()["stats"]["on_time"] == 8


def test_unknown_and_malformed_plan_id_prompt_replan(client):
    for pid, code in [("0" * 16, "plan_not_found"), ("J1", "plan_not_found"),
                      ("../etc/passwd", "plan_not_found")]:
        resp = client.post("/api/reschedule", json={"plan_id": pid, "assoc_id": "J1"})
        assert resp.status_code == 400, pid
        body = resp.get_json()
        assert body["ok"] is False and body["code"] == code
        assert "重新" in body["error"] and "初排" in body["error"]


def test_token_reschedule_requires_assoc_id(client):
    plan = client.post("/api/plan", json=E.DEFAULT_CONFIG).get_json()
    resp = client.post("/api/reschedule", json={"plan_id": plan["plan_id"]})
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "assoc_missing"


def test_plan_save_failure_returns_reason(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    bad_store = PlanStore(blocker)  # 存储路径是一个文件 → 无法创建目录/写文件
    app = create_app(store=bad_store)
    app.testing = True
    with app.test_client() as c:
        resp = c.post("/api/plan", json=E.DEFAULT_CONFIG)
        assert resp.status_code == 500
        body = resp.get_json()
        assert body["ok"] is False and body["code"] == "plan_save_failed"
        assert "保存失败" in body["error"] or "存储" in body["error"]


def test_legacy_reschedule_full_request_still_supported(client):
    plan = client.post("/api/plan", json=E.DEFAULT_CONFIG).get_json()
    resp = client.post("/api/reschedule", json={
        "config": E.DEFAULT_CONFIG,
        "joins": plan["joins"],
        "assoc_id": "J1",
    })
    assert resp.status_code == 200
    assert resp.get_json()["stats"]["on_time"] == 8


def test_health_reports_plan_store(client, store):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True
    assert body["plan_store"]["ttl_seconds"] == 900
    assert body["plan_store"]["dir"].endswith("plans")
    assert isinstance(body["plan_store"]["active_plans"], int)
    # API 响应带 worker pid 头（多 worker 核对用）
    plan_resp = client.post("/api/plan", json=E.DEFAULT_CONFIG)
    assert plan_resp.headers.get("X-Server-Pid")


def test_plans_alias_route_same_as_plan(client):
    resp = client.post("/api/plans", json=E.DEFAULT_CONFIG)
    assert resp.status_code == 200
    assert HEX16.match(resp.get_json()["plan_id"])
