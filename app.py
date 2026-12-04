"""Flask 演练页应用：冷库门 Wi-Fi 换接入点扫码逾期推演。

路由
----
GET  /                     演练页面
GET  /api/health           健康检查（含计划存储状态）
GET  /api/defaults         内置示例配置
POST /api/plan             提交配置 → 最优初排；先持久化输入与接入序列，
                           再返回固定长度 ``plan_id``（15 分钟有效）
POST /api/plans            /api/plan 的REST风格别名（同一处理）
POST /api/reschedule       失败续排，两种请求体都支持：
                           * 新版薄请求（慢网）：``{"plan_id": "<16位编号>",
                             "assoc_id": "J1"}`` —— 只上传计划编号与关联号；
                           * 旧版完整请求：``{"config": {...}, "joins": [...],
                             "assoc_id": "J1"}`` —— 保持向后兼容、无状态。

计划编号存储见 :mod:`plan_store`：文件共享存储，两个 Gunicorn worker 均可取用，
服务重启后在 TTL 内依然有效；过期/不存在返回 400 与 ``code``，前端据此提示
“重新初排”并保留页上已有时间线。
"""

from __future__ import annotations

import logging
import os
from typing import Any

from flask import Flask, jsonify, render_template, request

from plan_store import (
    PlanExpired,
    PlanNotFound,
    PlanStore,
    PlanStoreError,
)
from simengine import (
    DEFAULT_CONFIG,
    ConfigError,
    normalize_config,
    plan_initial,
    reschedule_at,
)

logger = logging.getLogger("coldstore-drill")

#: 新版薄请求中计划编号的字段名候选（主名在前，其余为兼容别名）。
_PLAN_ID_KEYS = ("plan_id", "plan_no", "plan_number", "plan_num", "plan_code",
                 "planId", "planNo", "planNumber", "planCode",
                 "plan_token", "planToken", "token", "id")
#: 关联号字段名候选。
_ASSOC_ID_KEYS = ("assoc_id", "assocId", "assoc", "join_id")


def _first_key(body: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = body.get(key)
        if value is not None and str(value).strip() != "":
            return value
    return None


def create_app(store: PlanStore | None = None) -> Flask:
    app = Flask(__name__)
    # 中文直接输出（Flask 3 的 JSON Provider 配置方式）
    app.json.ensure_ascii = False

    # 计划编号存储：默认文件目录 + 15 分钟 TTL；测试可注入 tmp 目录/短 TTL/假时钟。
    plan_store = store if store is not None else PlanStore()
    app.extensions["plan_store"] = plan_store

    # 启动时先清理一轮过期计划（多 worker 各自执行也幂等），释放历史空间。
    try:
        removed = plan_store.cleanup_expired()
        if removed:
            logger.info("启动清理：删除 %d 个过期计划编号", removed)
    except Exception:  # noqa: BLE001 - 清理失败不阻止服务启动
        logger.warning("启动清理过期计划失败", exc_info=True)

    @app.after_request
    def _add_worker_header(resp):  # noqa: ANN202 - Flask 钩子签名固定
        # 便于在多 worker 部署下核对“任一 worker 都能取用同一计划编号”。
        if request.path.startswith("/api/"):
            resp.headers["X-Server-Pid"] = str(os.getpid())
        return resp

    @app.get("/")
    def index() -> str:
        return render_template("index.html", default_config=DEFAULT_CONFIG)

    @app.get("/api/health")
    def health() -> tuple[Any, int]:
        store_info: dict[str, Any] = {
            "dir": str(plan_store.directory),
            "ttl_seconds": plan_store.ttl_seconds,
        }
        try:
            store_info["active_plans"] = plan_store.count_active()
        except Exception:  # noqa: BLE001 - 健康检查不因存储统计失败而失败
            logger.warning("计划存储统计失败", exc_info=True)
        return jsonify({"ok": True, "service": "coldstore-wifi-drill",
                        "plan_store": store_info}), 200

    @app.get("/api/defaults")
    def defaults() -> tuple[Any, int]:
        return jsonify({"ok": True, "config": DEFAULT_CONFIG}), 200

    def _create_plan() -> tuple[Any, int]:
        raw = request.get_json(silent=True)
        try:
            cfg = normalize_config(raw)
            result = plan_initial(cfg)
        except ConfigError as exc:
            return jsonify({"ok": False, "code": "config_invalid",
                            "error": str(exc)}), 400
        except Exception:  # noqa: BLE001 - 演练工具需要把错误结构化返回页面
            logger.exception("初排计算失败")
            return jsonify({"ok": False, "code": "plan_compute_failed",
                            "error": "初排计算失败，请检查输入"}), 500

        # 关键顺序：先把“当时的输入 + 初排接入序列”持久化，成功后才生成/发放编号。
        try:
            stored = plan_store.create(raw if isinstance(raw, dict) else {},
                                       result["joins"])
        except PlanStoreError as exc:
            logger.exception("初排计划保存失败")
            # 保存失败：说明原因；不发放编号，页面保留已有时间线。
            return jsonify({"ok": False, "code": "plan_save_failed",
                            "error": str(exc)}), 500

        return jsonify({
            "ok": True,
            "config": cfg,
            # 固定长度计划编号（同时给多个等价键名，兼容不同调用方）。
            "plan_id": stored.plan_id,
            "plan_no": stored.plan_id,
            "plan_code": stored.plan_id,
            **stored.meta(),
            **result,
        }), 200

    app.post("/api/plan")(_create_plan)
    app.post("/api/plans")(_create_plan)

    def _reschedule_by_token(plan_id: str, assoc_id: str) -> tuple[Any, int] | None:
        """新版薄请求：凭编号取回该页自己的初排上下文续算。

        返回 ``None`` 表示不是 token 模式（调用方走旧版完整请求）。
        """
        if plan_id is None:
            return None
        try:
            # get 成功即“已取到计划”：此后计算全程使用内存记录，过期也照常算完。
            stored = plan_store.get(str(plan_id).strip())
        except PlanExpired as exc:
            logger.info("续排被拒：计划编号已过期 %s", exc.plan_id)
            ttl = float(plan_store.ttl_seconds)
            ttl_text = f"{int(ttl // 60)} 分钟" if ttl >= 60 and ttl % 60 == 0 else f"{ttl:g} 秒"
            return jsonify({
                "ok": False,
                "code": "plan_expired",
                "plan_id": exc.plan_id,
                "error": (
                    f"计划编号 {exc.plan_id} 已失效：每个编号从生成起仅有效 {ttl_text}。"
                    "请点击「生成最优初排」重新初排，再点选关联。"
                ),
            }), 400
        except PlanNotFound:
            return jsonify({
                "ok": False,
                "code": "plan_not_found",
                "error": (
                    f"计划编号 {str(plan_id)[:4]}… 不存在或已失效"
                    "（编号仅在生成后 15 分钟内有效，且需由本服务保存）。"
                    "请重新生成初排后再点选关联。"
                ),
            }), 400
        except PlanStoreError as exc:
            logger.exception("读取计划编号失败")
            return jsonify({"ok": False, "code": "plan_store_error",
                            "error": str(exc)}), 500

        if not assoc_id or not str(assoc_id).strip():
            return jsonify({"ok": False, "code": "assoc_missing",
                            "error": "缺少要模拟失败的关联号 assoc_id"}), 400
        assoc_id = str(assoc_id).strip()

        try:
            cfg = normalize_config(stored.config)
            result = reschedule_at(cfg, stored.joins, assoc_id)
        except ConfigError as exc:
            return jsonify({"ok": False, "code": "reschedule_invalid",
                            "error": str(exc)}), 400
        except Exception:  # noqa: BLE001
            logger.exception("凭计划编号失败续排计算失败")
            return jsonify({"ok": False, "code": "reschedule_failed",
                            "error": "失败续排计算失败，请重新初排后重试"}), 500

        return jsonify({
            "ok": True,
            "config": cfg,
            "plan_id": stored.plan_id,
            "plan_no": stored.plan_id,
            **stored.meta(),
            **result,
        }), 200

    @app.post("/api/reschedule")
    def api_reschedule() -> tuple[Any, int]:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"ok": False, "code": "bad_request",
                            "error": "请求体必须是 JSON 对象"}), 400

        plan_id = _first_key(body, _PLAN_ID_KEYS)
        assoc_id = _first_key(body, _ASSOC_ID_KEYS)

        # 新版薄请求优先：只有计划编号 + 关联号（慢网最小上传）。
        if plan_id is not None:
            token_resp = _reschedule_by_token(plan_id, assoc_id or "")
            if token_resp is not None:
                return token_resp
            # 理论不可达（plan_id 非空时上面必返回响应），兜底走旧版。

        # 旧版完整请求：{config, joins, assoc_id}，无状态，保持完全兼容。
        try:
            cfg = normalize_config(body.get("config"))
            joins = body.get("joins")
            if not isinstance(joins, list) or not joins:
                raise ConfigError("缺少当前计划的 joins 接入序列")
            if not assoc_id:
                raise ConfigError("缺少要模拟失败的关联 id（assoc_id）")
            result = reschedule_at(cfg, joins, str(assoc_id).strip())
        except ConfigError as exc:
            return jsonify({"ok": False, "code": "config_invalid",
                            "error": str(exc)}), 400
        except Exception:  # noqa: BLE001
            logger.exception("失败续排计算失败")
            return jsonify({"ok": False, "code": "reschedule_failed",
                            "error": "失败续排计算失败，请检查输入"}), 500
        return jsonify({"ok": True, "config": cfg, **result}), 200

    return app


app = create_app()


if __name__ == "__main__":
    # 本地自测直接运行；容器内使用 gunicorn（见 Dockerfile / docker-compose.yml）
    app.run(host="0.0.0.0", port=5000, debug=False)
