"""PlanStore 单元测试：固定长度编号、15 分钟 TTL、文件共享/重启持久、清理复用。"""
import json
import re
import time

import pytest

from plan_store import (
    PLAN_ID_LENGTH,
    PlanExpired,
    PlanNotFound,
    PlanStore,
    PlanStoreError,
    generate_plan_id,
)

HEX16 = re.compile(r"^[0-9a-f]{16}$")


def make_config():
    return {
        "scan_sec": 2, "assoc_sec": 3, "initial_ap": "ap1",
        "aps": [
            {"id": "ap1", "name": "A", "start": 0, "end": 12},
            {"id": "ap2", "name": "B", "start": 14, "end": 60},
        ],
        "records": [{"id": "R1", "scan_time": 0, "deadline": 4}],
    }


def make_joins():
    return [{"id": "J1", "start": 12, "target": "ap2",
              "scan_sec": 2, "assoc_sec": 3, "scan_start": 12,
              "assoc_start": 14, "end": 17}]


def test_generate_plan_id_is_fixed_length_hex_and_unique():
    ids = {generate_plan_id() for _ in range(200)}
    assert len(ids) == 200
    assert all(HEX16.match(pid) and len(pid) == PLAN_ID_LENGTH == 16 for pid in ids)


def test_create_writes_json_file_and_get_roundtrips(tmp_path):
    store = PlanStore(tmp_path / "plans", ttl_seconds=900)
    cfg, joins = make_config(), make_joins()
    stored = store.create(cfg, joins)

    assert HEX16.match(stored.plan_id)
    assert stored.ttl_seconds == 900
    assert stored.expires_at - stored.created_at == pytest.approx(900)
    assert stored.path.is_file()
    assert stored.path.name == f"{stored.plan_id}.json"

    raw = json.loads(stored.path.read_text(encoding="utf-8"))
    assert raw["schema"] == "coldstore-plan/1"
    assert raw["config"] == cfg and raw["joins"] == joins
    assert raw["created_at"] == stored.created_at and raw["expires_at"] == stored.expires_at

    again = store.get(stored.plan_id)
    assert again.config == cfg and again.joins == joins
    assert again.plan_id == stored.plan_id


def test_new_store_instance_simulates_process_restart(tmp_path):
    """模拟服务重启：新建 PlanStore（无内存状态）仍能在 TTL 内取回编号。"""
    d = tmp_path / "plans"
    first = PlanStore(d, ttl_seconds=900)
    stored = first.create(make_config(), make_joins())

    restarted = PlanStore(d, ttl_seconds=900)  # 新进程/新 worker 视角
    got = restarted.get(stored.plan_id)
    assert got.config["records"][0]["id"] == "R1"
    assert got.joins[0]["id"] == "J1"
    assert restarted.count_active() == 1


def test_ttl_expiry_raises_and_deletes_file(tmp_path):
    now = [1000.0]
    store = PlanStore(tmp_path / "plans", ttl_seconds=10, clock=lambda: now[0])
    stored = store.create(make_config(), make_joins())

    # 有效期内（边界前一秒）可取
    now[0] = 1009.0
    assert store.get(stored.plan_id).plan_id == stored.plan_id

    # 到点（now >= expires_at = 1010）失效
    now[0] = 1010.0
    with pytest.raises(PlanExpired) as ei:
        store.get(stored.plan_id)
    assert ei.value.plan_id == stored.plan_id
    assert not stored.path.exists()  # 取回过期记录时顺手清理


def test_expired_plan_loaded_in_memory_still_computes(tmp_path):
    """“已取到计划的续排遇到过期仍要算完”：get 成功后即使时钟越过 TTL，
    内存中的配置/序列仍可完成续排计算（不复查、不依赖文件）。"""
    import simengine as E

    now = [time.time()]
    store = PlanStore(tmp_path / "plans", ttl_seconds=10, clock=lambda: now[0])
    cfg_raw = E.DEFAULT_CONFIG
    plan = E.plan_initial(E.normalize_config(cfg_raw))
    stored = store.create(cfg_raw, plan["joins"])

    loaded = store.get(stored.plan_id)  # 已取到计划
    now[0] += 60  # 计算期间编号“过期”
    cfg = E.normalize_config(loaded.config)
    rs = E.reschedule_at(cfg, loaded.joins, "J1")  # 照常算完
    assert rs["mode"] == "rescheduled"
    assert rs["stats"]["on_time"] == 8
    assert [o["id"] for o in rs["overdue"]] == ["R8", "R9"]


def test_cleanup_expired_frees_space_for_new_plans(tmp_path):
    now = [0.0]
    store = PlanStore(tmp_path / "plans", ttl_seconds=10, clock=lambda: now[0])
    p1 = store.create(make_config(), make_joins())
    p2 = store.create(make_config(), make_joins())
    p3 = store.create(make_config(), make_joins())
    assert len(store.list_plan_ids()) == 3

    # 全部过期后清理
    now[0] = 100.0
    removed = store.cleanup_expired()
    assert removed == 3
    assert store.list_plan_ids() == []
    assert store.count_active() == 0

    # 释放的空间可供后续初排复用：新编号正常写入
    now[0] = 200.0
    p4 = store.create(make_config(), make_joins())
    assert p4.plan_id not in (p1.plan_id, p2.plan_id, p3.plan_id)
    assert store.list_plan_ids() == [p4.plan_id]
    assert store.cleanup_expired() == 0  # 新计划未过期


def test_cleanup_keeps_unexpired_and_removes_corrupt(tmp_path):
    now = [0.0]
    store = PlanStore(tmp_path / "plans", ttl_seconds=100, clock=lambda: now[0])
    alive = store.create(make_config(), make_joins())
    # 手工放入一个过期记录
    old = store.create(make_config(), make_joins())
    record_path = old.path
    data = json.loads(record_path.read_text())
    data["created_at"] = 0.0
    data["expires_at"] = 1.0
    record_path.write_text(json.dumps(data), encoding="utf-8")
    # 损坏文件
    corrupt = tmp_path / "plans" / ("a" * 16 + ".json")
    corrupt.write_text("{not json", encoding="utf-8")

    removed = store.cleanup_expired(now=50)
    assert removed == 2  # 过期 old + 损坏 corrupt
    assert alive.path.exists()
    assert not record_path.exists() and not corrupt.exists()
    assert store.count_active(now=50) == 1


def test_malformed_or_unknown_id_raises_not_found(tmp_path):
    store = PlanStore(tmp_path / "plans")
    for bad in ["J1", "../etc/passwd", "abc", "0" * 15, "z" * 16, "", "0" * 17]:
        with pytest.raises(PlanNotFound):
            store.get(bad)
    with pytest.raises(PlanNotFound):
        store.get("0" * 16)  # 合法格式但不存在


def test_save_to_unwritable_directory_raises_store_error(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("i am a file", encoding="utf-8")
    store = PlanStore(blocker)  # 目录路径实际是一个文件
    with pytest.raises(PlanStoreError) as ei:
        store.create(make_config(), make_joins())
    assert "保存失败" in str(ei.value) or "不可用" in str(ei.value)


def test_create_bad_payload_raises_store_error(tmp_path):
    store = PlanStore(tmp_path / "plans")
    with pytest.raises(PlanStoreError):
        store.create("not-a-dict", [])  # type: ignore[arg-type]
    with pytest.raises(PlanStoreError):
        store.create({}, "not-a-list")  # type: ignore[arg-type]
