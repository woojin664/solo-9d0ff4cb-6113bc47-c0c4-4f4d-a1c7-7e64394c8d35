"""Flask 路由与网页契约测试（使用 Flask test client，无需起端口）。"""
import json

import pytest

from app import create_app
import simengine as E


@pytest.fixture()
def client():
    app = create_app()
    app.testing = True
    with app.test_client() as c:
        yield c


def test_index_page_served_with_form_and_defaults(client):
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "冷库门 Wi-Fi 换接入点" in html
    assert 'id="scanSec"' in html and 'id="assocSec"' in html
    assert 'id="recordRows"' in html
    assert 'id="timelineList"' in html and 'id="gantt"' in html
    assert "/api/plan" in html and "/api/reschedule" in html
    # 内置示例 JSON 注入
    assert "default-config" in html
    assert "冷库门外侧 AP-B" in html


def test_static_assets(client):
    js = client.get("/static/js/app.js")
    css = client.get("/static/css/styles.css")
    assert js.status_code == 200 and b"simulateFailure" in js.data
    assert css.status_code == 200 and b"tl-assoc" in css.data


def test_health_and_defaults(client):
    assert client.get("/api/health").get_json()["ok"] is True
    data = client.get("/api/defaults").get_json()
    assert data["ok"] is True
    assert len(data["config"]["aps"]) == 2
    assert len(data["config"]["records"]) == 10


def test_plan_endpoint_default_scenario(client):
    resp = client.post("/api/plan", json=E.DEFAULT_CONFIG)
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert data["stats"]["on_time"] == 9
    assert data["stats"]["overdue_count"] == 1
    assert [o["id"] for o in data["overdue"]] == ["R8"]
    assert len(data["rows"]) == 61
    assert data["associations"][0]["assoc_id"] == "J1"
    # 返回的 config 已归一化（windows 为数组）
    assert data["config"]["aps"][0]["windows"] == [[0, 12]]


def test_plan_validation_error(client):
    bad = json.loads(json.dumps(E.DEFAULT_CONFIG))
    bad["aps"][0]["end"] = 99
    resp = client.post("/api/plan", json=bad)
    assert resp.status_code == 400
    data = resp.get_json()
    assert data["ok"] is False and "60" in data["error"]


def test_reschedule_endpoint_full_flow(client):
    plan = client.post("/api/plan", json=E.DEFAULT_CONFIG).get_json()
    assoc_id = plan["associations"][0]["assoc_id"]  # J1

    resp = client.post("/api/reschedule", json={
        "config": E.DEFAULT_CONFIG,
        "joins": plan["joins"],
        "assoc_id": assoc_id,
    })
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert data["mode"] == "rescheduled"
    assert data["failure"]["t"] == 14
    assert data["stats"]["preserved_count"] == 7
    assert [d["id"] for d in data["preserved"]] == ["R1", "R2", "R3", "R4", "R5", "R6", "R7"]
    assert data["stats"]["on_time"] == 8
    assert [o["id"] for o in data["overdue"]] == ["R8", "R9"]
    assert len(data["rows"]) == 61
    # 续排后仍带可点击的新关联（RS1），前端在续排模式下不启用点击
    assert data["associations"][0]["assoc_id"] == "RS1"


def test_reschedule_bad_assoc(client):
    plan = client.post("/api/plan", json=E.DEFAULT_CONFIG).get_json()
    resp = client.post("/api/reschedule", json={
        "config": E.DEFAULT_CONFIG,
        "joins": plan["joins"],
        "assoc_id": "GHOST",
    })
    assert resp.status_code == 400
    assert resp.get_json()["ok"] is False


def test_reschedule_requires_config(client):
    resp = client.post("/api/reschedule", json={"joins": [], "assoc_id": "J1"})
    assert resp.status_code == 400
