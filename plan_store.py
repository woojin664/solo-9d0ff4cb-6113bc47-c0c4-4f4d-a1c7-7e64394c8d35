"""计划编号存储：慢网续排的“薄请求”服务端支撑。

业务背景
--------
冷库网络慢，值班员在演练页点选关联失败时，浏览器不再上传完整配置与接入序列，
只上传一个**固定长度的计划编号** ``plan_id`` 与所点的关联号 ``assoc_id``。

因此初排（``POST /api/plan``）必须先把“当时的输入配置”和“初排接入序列”
持久化保存，再把编号发给页面；之后 ``POST /api/reschedule`` 仅凭编号即可取回
该页自己的初排上下文续算——即使两个浏览器页面都点了 ``J1``，也各自按各自
编号下保存的初排续算，互不串扰。

存储语义
~~~~~~~~
* 每个编号从**生成时刻**起单独有效 ``PLAN_TTL_SECONDS``（默认 900 秒 = 15 分钟），
  过期后取回会抛 :class:`PlanExpired`，接口据此提示“重新初排”。
* 记录以 JSON 文件形式落在共享存储目录（默认 ``<项目根>/data/plans``，
  容器内由 Compose 命名卷挂到 ``/app/data``）。两个 Gunicorn worker 是同一
  容器内的两个进程、共享该文件系统，因此任一 worker 都能取用同一编号；
  服务/容器进程重启后文件仍在，编号在 TTL 内依然有效。
* 写入采用“临时文件 + ``os.replace`` 原子替换”，编号用随机十六进制并做
  文件名严格校验，避免并发写坏与路径穿越。
* :meth:`PlanStore.cleanup_expired` 删除所有过期计划文件，释放磁盘空间；
  后续初排写入新编号即复用该目录空间。每次保存/取回都会顺带做 Best-effort
  清理，也可由运维/自测显式调用。
* 续排请求一旦通过 :meth:`PlanStore.get` 把计划读入内存，后续计算只使用内存
  中的配置与序列，不再复查 TTL / 不依赖文件，因此“已取到计划的续排遇到过期
  仍要算完”（清理线程/并发删除文件都不影响本次计算）。

本模块只依赖标准库，便于在 pytest 中用 ``tmp_path`` + 假时钟做确定性测试。
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

#: 编号固定长度（``secrets.token_hex(8)`` 恰好 16 个小写十六进制字符）。
PLAN_ID_LENGTH = 16

#: 默认有效期 15 分钟（秒）。任务要求“每个编号从生成起单独有效 15 分钟”。
PLAN_TTL_SECONDS = 15 * 60

#: 编号合法字符（同时保证可直接用作文件名、URL 片段，且杜绝路径穿越）。
_PLAN_ID_RE = re.compile(rf"^[0-9a-f]{{{PLAN_ID_LENGTH}}}$")

_STORE_SCHEMA = "coldstore-plan/1"


class PlanStoreError(RuntimeError):
    """计划存储本身不可用（目录无法创建/写入、记录损坏等）。

    与 :class:`PlanExpired` / :class:`PlanNotFound` 不同：这是服务端存储故障，
    接口应返回 500 并向页面说明原因（“保存初排失败”）。
    """


class PlanNotFound(KeyError):
    """编号格式非法或不存在（可能从未生成、文件名被清理）。"""

    def __init__(self, plan_id: str):
        self.plan_id = plan_id
        super().__init__(f"计划编号不存在：{plan_id!r}")


class PlanExpired(Exception):
    """编号已超过其独立的 15 分钟有效期。"""

    def __init__(self, plan_id: str, created_at: float, expires_at: float, now: float):
        self.plan_id = plan_id
        self.created_at = created_at
        self.expires_at = expires_at
        self.now = now
        super().__init__(
            f"计划编号 {plan_id} 已于 {expires_at:.0f}s 到期（当前 {now:.0f}s）"
        )


def default_store_dir() -> Path:
    """计划存储目录：环境变量优先，否则用项目根下 ``data/plans``。

    ``plan_store.py`` 与 ``app.py`` 同在项目根（容器内为 ``/app``），
    因此 ``Path(__file__).resolve().parent / "data" / "plans"`` 在本地与
    容器中都指向应用目录下的持久化位置；Compose 会把命名卷挂到 ``/app/data``。
    """
    env_dir = os.environ.get("COLDSTORE_PLANS_DIR") or os.environ.get("PLAN_STORE_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    return Path(__file__).resolve().parent / "data" / "plans"


def default_ttl_seconds() -> float:
    """读取 TTL：环境变量 ``COLDSTORE_PLAN_TTL_SECONDS`` / ``PLAN_TTL_SECONDS``，
    非法或未设置时用 :data:`PLAN_TTL_SECONDS`（900）。"""
    for key in ("COLDSTORE_PLAN_TTL_SECONDS", "PLAN_TTL_SECONDS", "PLAN_TTL"):
        raw = os.environ.get(key)
        if raw is None or str(raw).strip() == "":
            continue
        try:
            value = float(str(raw).strip())
        except ValueError:
            continue
        if value > 0:
            return value
    return float(PLAN_TTL_SECONDS)


def generate_plan_id() -> str:
    """生成一个固定长度的随机计划编号（16 位小写十六进制）。"""
    return secrets.token_hex(PLAN_ID_LENGTH // 2)


def record_expires_at(record: dict[str, Any], path: Path | None, ttl_default: float) -> float:
    """计算记录的到期时刻。

    以记录内 ``created_at + ttl`` 为准；同时参考文件 mtime（原子替换时 mtime
    即生成时刻），取两者中更早的到期点——这样把存储文件时间戳回拨也能如实现
    实模拟“编号已生成很久”的过期场景。
    """
    created_at = float(record.get("created_at", 0.0))
    ttl = float(record.get("ttl_seconds", ttl_default))
    expires = float(record.get("expires_at", created_at + ttl))
    if path is not None:
        try:
            mtime = path.stat().st_mtime
            expires = min(expires, mtime + ttl)
        except OSError:
            pass
    return expires


@dataclass(frozen=True)
class StoredPlan:
    """从存储中取回的一份初排上下文（内存对象，与文件后续状态脱钩）。"""

    plan_id: str
    created_at: float
    expires_at: float
    ttl_seconds: float
    config: dict[str, Any]
    joins: list[dict[str, Any]]
    path: Path

    def meta(self) -> dict[str, Any]:
        """对外暴露的编号元信息（不含配置/序列正文）。"""
        return {
            "plan_id": self.plan_id,
            "plan_no": self.plan_id,
            "plan_number": self.plan_id,
            "plan_code": self.plan_id,
            "planId": self.plan_id,
            "planNo": self.plan_id,
            "planNumber": self.plan_id,
            "planCode": self.plan_id,
            "id": self.plan_id,
            "ttl_seconds": self.ttl_seconds,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }


class PlanStore:
    """基于文件系统的计划编号存储（进程内线程安全 + 跨进程/跨 worker 可见）。"""

    def __init__(
        self,
        directory: str | Path | None = None,
        ttl_seconds: float | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.directory = Path(directory) if directory is not None else default_store_dir()
        # 显式参数 > 环境变量 > 模块常量；测试可注入很短的 TTL 或假时钟。
        self.ttl_seconds = float(ttl_seconds) if ttl_seconds is not None else default_ttl_seconds()
        # 每次调用都走 time.time 模块属性，便于 monkeypatch time.time 模拟时间。
        self._clock = clock or time.time
        self._write_lock = threading.RLock()

    # ------------------------------------------------------------------
    # 基础路径 / 校验
    # ------------------------------------------------------------------

    def _now(self) -> float:
        return float(self._clock())

    def path_for(self, plan_id: str) -> Path:
        if not isinstance(plan_id, str) or not _PLAN_ID_RE.match(plan_id):
            # 非法编号一律按“不存在”处理，且绝不拼接用户输入到路径。
            raise PlanNotFound(str(plan_id))
        return self.directory / f"{plan_id}.json"

    def _ensure_dir(self) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise PlanStoreError(
                f"计划存储目录不可用：{self.directory}（{exc}）。"
                "请检查服务器磁盘与目录权限，或设置 COLDSTORE_PLANS_DIR 指向可写目录。"
            ) from exc

    # ------------------------------------------------------------------
    # 写入（初排保存）
    # ------------------------------------------------------------------

    def create(
        self,
        config: dict[str, Any],
        joins: list[dict[str, Any]],
        ttl_seconds: float | None = None,
    ) -> StoredPlan:
        """保存“当时的输入配置 + 初排接入序列”，生成并返回固定长度编号。

        先完成持久化（原子替换 + fsync），调用方随后才能把编号发给页面——
        即“先保存，再发编号”。保存失败抛 :class:`PlanStoreError`，
        此时不应向页面发放编号。
        """
        if not isinstance(config, dict):
            raise PlanStoreError("无法保存初排：配置不是 JSON 对象")
        if not isinstance(joins, list):
            raise PlanStoreError("无法保存初排：接入序列 joins 不是数组")

        ttl = float(ttl_seconds) if ttl_seconds is not None else self.ttl_seconds
        if ttl <= 0:
            raise PlanStoreError("计划有效期必须为正数秒")

        with self._write_lock:
            self._ensure_dir()
            now = self._now()
            plan_id = generate_plan_id()
            # 随机碰撞兜底（概率可忽略，仍保证不覆盖已有计划）。
            final_path = self.directory / f"{plan_id}.json"
            for _ in range(8):
                if not final_path.exists():
                    break
                plan_id = generate_plan_id()
                final_path = self.directory / f"{plan_id}.json"
            else:
                raise PlanStoreError("计划编号生成多次碰撞，请稍后重试")

            record = {
                "schema": _STORE_SCHEMA,
                "plan_id": plan_id,
                "created_at": now,
                "ttl_seconds": ttl,
                "expires_at": now + ttl,
                "config": config,
                "joins": joins,
            }

            tmp_path = self.directory / f".{plan_id}.json.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                payload = json.dumps(record, ensure_ascii=False, indent=2)
                with open(tmp_path, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_path, final_path)
                self._fsync_directory()
            except OSError as exc:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise PlanStoreError(
                    f"初排计划保存失败：写入存储目录 {self.directory} 时出错（{exc}）。"
                    "请检查磁盘空间与目录写权限后重新生成初排。"
                ) from exc

        # 保存成功后顺带清理过期计划（清理失败不影响本次编号发放）。
        try:
            self.cleanup_expired()
        except Exception:  # noqa: BLE001 - 清理是 best-effort
            pass

        return StoredPlan(
            plan_id=plan_id,
            created_at=now,
            expires_at=now + ttl,
            ttl_seconds=ttl,
            config=config,
            joins=joins,
            path=final_path,
        )

    def _fsync_directory(self) -> None:
        """fsync 目录，保证重命名落盘（进程/主机异常后记录仍在）。"""
        try:
            flags = os.O_RDONLY
            if hasattr(os, "O_DIRECTORY"):
                flags |= os.O_DIRECTORY
            fd = os.open(self.directory, flags)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            # 某些文件系统（如部分容器卷/网络盘）不支持目录 fsync，忽略。
            pass

    # ------------------------------------------------------------------
    # 读取（续排凭编号取回）
    # ------------------------------------------------------------------

    def get(self, plan_id: str) -> StoredPlan:
        """按编号取回计划；过期抛 :class:`PlanExpired`，不存在抛 :class:`PlanNotFound`。

        成功返回后，调用方持有内存中的 ``config/joins``，后续计算与 TTL/文件
        状态无关——这保证“已取到计划的续排遇到过期仍要算完”。
        """
        path = self.path_for(plan_id)
        if not path.is_file():
            raise PlanNotFound(plan_id)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                record = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            raise PlanStoreError(f"计划编号 {plan_id} 的存储记录无法读取：{exc}") from exc

        if not isinstance(record, dict):
            raise PlanStoreError(f"计划编号 {plan_id} 的存储记录格式不正确")

        now = self._now()
        created_at = float(record.get("created_at", 0.0))
        ttl_value = float(record.get("ttl_seconds", self.ttl_seconds))
        expires_at = record_expires_at(record, path, self.ttl_seconds)
        if now >= expires_at:
            # 过期：顺手删除，释放空间；删除失败也不改变“已失效”的结论。
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            raise PlanExpired(plan_id, created_at, expires_at, now)

        config = record.get("config")
        joins = record.get("joins")
        if not isinstance(config, dict) or not isinstance(joins, list):
            raise PlanStoreError(f"计划编号 {plan_id} 的记录缺少 config/joins 内容")

        return StoredPlan(
            plan_id=plan_id,
            created_at=created_at,
            expires_at=expires_at,
            ttl_seconds=ttl_value,
            config=config,
            joins=joins,
            path=path,
        )

    # ------------------------------------------------------------------
    # 清理与统计
    # ------------------------------------------------------------------

    def cleanup_expired(self, now: float | None = None) -> int:
        """删除所有已过期的计划文件与残留临时文件，返回删除的计划文件数。

        只删除 ``<16hex>.json`` 形态且确已过期的记录；未过期编号在其 15 分钟
        有效期内绝不删除。释放出的目录空间可供后续初排写入新编号复用。
        """
        if not self.directory.is_dir():
            return 0
        current = self._now() if now is None else float(now)
        removed = 0
        for path in sorted(self.directory.iterdir()):
            name = path.name
            try:
                if _PLAN_ID_RE.match(name[:-5]) and name.endswith(".json"):
                    expired = False
                    try:
                        with open(path, "r", encoding="utf-8") as fh:
                            record = json.load(fh)
                        expires_at = record_expires_at(record, path, self.ttl_seconds)
                        expired = current >= expires_at
                    except (OSError, json.JSONDecodeError, ValueError, TypeError):
                        # 损坏/不可读的计划文件无法再用于续排，清理掉以释放空间。
                        expired = True
                    if expired:
                        path.unlink(missing_ok=True)
                        removed += 1
                elif name.startswith(".") and name.endswith(".tmp"):
                    # 上次写入崩溃残留的临时文件（属于本存储命名），直接清理。
                    path.unlink(missing_ok=True)
            except OSError:
                # 单个文件清理失败不影响其余文件与本次请求。
                continue
        return removed

    def count_active(self, now: float | None = None) -> int:
        """统计当前仍在有效期内的计划数（不触发删除）。"""
        if not self.directory.is_dir():
            return 0
        current = self._now() if now is None else float(now)
        active = 0
        for path in self.directory.glob("*.json"):
            if not _PLAN_ID_RE.match(path.stem):
                continue
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    record = json.load(fh)
                expires_at = record_expires_at(record, path, self.ttl_seconds)
                if current < expires_at:
                    active += 1
            except (OSError, json.JSONDecodeError, ValueError, TypeError):
                continue
        return active

    def list_plan_ids(self) -> list[str]:
        """列出目录下全部合法编号文件名（测试/运维用）。"""
        if not self.directory.is_dir():
            return []
        return sorted(p.stem for p in self.directory.glob("*.json") if _PLAN_ID_RE.match(p.stem))
