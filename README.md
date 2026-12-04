# 冷库门 Wi-Fi 换接入点 · 扫码逾期演练台

盘点枪经过冷库门时可能从一个 Wi-Fi 接入点（AP）切换到另一个。本项目用一个
Flask 演练页把「按秒接入 / 发单 / 逾期」过程离散化，自动求出**按时送达笔数最多**
的换点安排，列出逐秒时间线与逾期记录；并支持在时间线上**点选一次关联模拟失败**，
系统从失败时刻断开重排，保留已送达记录与送达时刻。

针对冷库网速慢的现场：初排成功时服务端先保存**当时的输入与接入序列**，再发放一个
**固定长度计划编号**（自生成起单独有效 15 分钟）；点选关联失败时，浏览器续排请求
**只上传计划编号和所点的关联号**，不再上传完整配置。编号存放在服务端文件存储中，
两个 Gunicorn worker 都能取用，服务重启后在有效期内仍有效；两个浏览器页面即使都点
`J1`，也各自按自己编号下的初排续算。编号失效时页面提示重新初排并保留已有时间线；
`/api/reschedule` 同时兼容旧版完整请求。

- 后端：Flask + 纯 Python 调度引擎（记忆化动态规划，无外部服务依赖）+ 标准库文件计划存储
- 前端：原生 HTML/CSS/JS（无构建步骤、无 CDN 依赖，离线可用）
- 部署：Docker Compose 一键启动（计划数据走命名卷持久化）

## 快速开始（Docker Compose，推荐）

```bash
docker compose up --build
```

启动后浏览器打开 <http://localhost:5000> 。容器内由 gunicorn（2 worker）提供服务，
`docker compose logs -f` 可看日志，`docker compose down` 停止（加 `-v` 会一并删除
计划编号卷）。

> 端口映射为 `5000:5000`，如被占用可修改 `docker-compose.yml` 的 `ports`。
> 计划编号保存在命名卷 `coldstore-wifi-drill-plans`（挂到 `/app/data`），
> 因此 `docker compose restart` / 重新 `up --build` 后，15 分钟有效期内的编号仍可续排。
> 可用环境变量调整：`COLDSTORE_PLANS_DIR`（存储目录，默认 `/app/data/plans`）、
> `COLDSTORE_PLAN_TTL_SECONDS`（编号有效期秒，默认 `900`）。

## 本地直接运行（不用 Docker）

需要 Python 3.10+：

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py                      # 监听 0.0.0.0:5000
# 或用与容器相同的入口：
gunicorn --bind 0.0.0.0:5000 --workers 2 app:app
```

打开 <http://127.0.0.1:5000> 。页面加载后会用内置示例自动生成初排。

## 页面怎么用

1. **填参数**（左侧表单）
   - 扫描目标耗时、关联耗时（整数秒，各 1–30s，合计 ≤ 60s）；
   - 两个 AP 的名称与可用时段（闭区间整数秒 `开始–结束`，0–60）；
   - 单选「初始接入点」（演练开始时盘点枪已挂在该 AP）；
   - 每笔扫码记录的**扫码时刻**与**送达期限**（0–60 整数秒），可增删行；
   - 「恢复示例」会载入内置的冷库门场景并立即重新计算。
2. **生成最优初排**：点击「生成最优初排」（页面打开时已自动执行一次）。
   服务端先保存本次输入与初排接入序列，再返回完整结果与一个 16 位固定长度
   **计划编号**（结果区徽标可见，标注 15 分钟有效与到期时刻）。右侧给出：
   按时/逾期/总数/接入次数/占用秒数统计、60 秒甘特总览、0–60s 逐秒时间线、
   逾期记录表、送达明细表。
3. **模拟关联失败（慢网薄请求）**：在初排时间线中点击任意橙色「关联」行（或
   甘特图中的橙色关联块）。浏览器只向 `/api/reschedule` 上传
   `{"plan_id": "<计划编号>", "assoc_id": "J1"}` 两个字段；服务端凭编号取回
   该页初排保存的输入与接入序列，在该关联**开始秒**注入失败、扫码枪断开，
   从该秒重排，保留失败前已送达记录及其送达时刻；页面显示失败横幅、红色失败
   标记与新时间线、统计与逾期清单。
   - **双页独立**：两个浏览器标签/窗口各打开本页会各自初排、各得各的编号；
     即使两页都点 `J1`，也分别按各自编号下的初排续算，互不串号。
   - **15 分钟有效期**：每个编号从生成起单独有效 15 分钟；文件存储在服务端
     共享目录，两个 Gunicorn worker 都能取用，服务重启后有效期内仍可用。
     编号过期/不存在时，页面错误框提示「计划编号已失效，请重新生成初排」并
     提供一键「重新生成初排」，**当前页已有的时间线保持不动**。
   - **保存失败**：若初排结果无法写入计划存储（目录不可写/磁盘问题），接口
     返回 500 与中文原因，页面错误框说明原因，同样不清空已有时间线。
4. 点击「↺ 重新生成初排」可回到未注入失败的最优初排（会申请新的计划编号），再次演练。

### 内置示例的预期结果

| 阶段 | 结果 |
| --- | --- |
| 最优初排 | 10 笔中 **9 笔按时**，`R8`（13s 扫码、期限 16s）逾期；J1 在 12s 开始扫描、14–16s 关联 AP-B、17s 接通，`R9` 于 17s 压线送达（期限 18s） |
| 点击 J1 关联（第 14s 失败）后续排 | 保留 `R1–R7` 共 7 笔及原送达时刻；新序列 RS1 于 14s 开始、19s 接通；最终 **8 笔按时**，逾期 `R8、R9`（R9 因失败重启接入而错过 18s 期限） |

这组数据专门用来展示「换点/关联失败会让哪些扫码记录逾期」。把期限调松或把
AP 时段调重叠，初排可能全部按时；调紧则会出现更多逾期——优化器始终给出当前
输入下的最大按时笔数安排。

## 调度语义（实现口径）

- 演练时长固定 60 秒，时间为整数秒时刻 `t∈[0,60]`；时间线逐秒成行（61 行）。
- AP 可用时段为闭区间 `[start,end]`，支持每个 AP 多个区间（API/引擎支持，
  页面表单目前每 AP 一个时段）。
- 接入序列从 `s` 开始：扫描 `scan_sec` 秒 → 紧接着关联 `assoc_sec` 秒，
  完成时刻 `c=s+scan_sec+assoc_sec`；**仅当目标 AP 在 `c` 可用才接通**，
  最早 `c` 秒可发单；整个接入期间暂停发单。
- 已连接 AP 在 `t` 可用时，每秒至多发一笔；只发队列中按
  `(扫码时刻, 输入序号)` 最早、且 `deadline ≥ t` 的记录；逾期记录不补发。
- 优化目标向量按字典序最大化：
  `(按时送达数, −接入序列数, −接入总秒数, −送达时刻之和)`，
  即先最大化按时笔数，并列时少换点、少占用、早送达。
- 求解器是带记忆化的时间步 DP，状态为 `(当前秒 t, 连接 AP 或 None, 待发队列元组)`；
  测试中用独立的无记忆暴力 DFS 对 250 组随机小规模配置对拍，结果一致。

## HTTP API

所有请求/响应均为 JSON，错误返回 HTTP 400/500 与 `{"ok":false,"error":"..."}`。

### `GET /api/health`
健康检查。

### `GET /api/defaults`
返回内置示例配置 `{"ok":true,"config":{...}}`。

### `POST /api/plan`
请求体就是配置对象：

```json
{
  "scan_sec": 2,
  "assoc_sec": 3,
  "initial_ap": "ap1",
  "aps": [
    {"id": "ap1", "name": "冷库门内侧 AP-A", "start": 0, "end": 12},
    {"id": "ap2", "name": "冷库门外侧 AP-B", "start": 14, "end": 60}
  ],
  "records": [
    {"id": "R1", "scan_time": 0, "deadline": 4}
  ]
}
```

响应包含：`plan_id`（16 位十六进制固定长度计划编号，等价键 `plan_no`/
`plan_code`/`planId`）、`ttl_seconds`（900）、`created_at`/`expires_at`（epoch 秒）、
`joins`（最优接入序列）、`rows`（61 行逐秒时间线）、`delivered`、`overdue`、
`associations`（可点选关联清单）、`stats`、`search`（DP 状态数与最优目标值）以及
归一化后的 `config`。服务端在返回编号前已把**原始请求配置与 `joins`** 原子写入
计划存储；保存失败返回 500 `code=plan_save_failed` 与中文原因，且不发放编号。
`POST /api/plans` 是同一处理的别名路由。

### `POST /api/reschedule`

支持两种请求体，新版页面使用第一种（慢网薄请求）：

```json
{ "plan_id": "a11f8e5cd4d28801", "assoc_id": "J1" }
```

服务端凭 `plan_id` 从共享文件存储取回该次初排保存的配置与接入序列（编号自生成
起 15 分钟内有效，两个 worker/重启后均可取用），定位 `assoc_id` 对应关联块的
开始秒 `f`（失败时刻），保留所有 `delivered_at < f` 的记录，再从 `f`、断线状态
用 DP 重排余下记录，返回合并后的 `rows/delivered/overdue/joins/stats` 与
`failure`、`preserved`、`plan_id`。请求一旦成功取回计划，后续计算只使用内存中的
记录，即使跨过 TTL 也会算完。

编号过期返回 HTTP 400 `{"ok":false,"code":"plan_expired","error":"…已失效…请…重新初排"}`；
编号不存在/格式非法返回 400 `code=plan_not_found`；缺少 `assoc_id` 返回
`code=assoc_missing`；关联号在该计划中不存在返回 400（沿用引擎校验）。

旧版完整请求（继续兼容，无状态，可对任意当前 `joins` 调用）：

```json
{
  "config": { "...": "与 /api/plan 相同的配置" },
  "joins": [ { "id": "J1", "start": 12, "target": "ap2" } ],
  "assoc_id": "J1"
}
```

服务端先对 `joins` 做确定性仿真，定位 `assoc_id` 对应关联块的开始秒 `f`
（失败时刻），保留所有 `delivered_at < f` 的记录，再从 `f`、断线状态用 DP
重排余下记录，返回合并结果。请求中若同时带 `plan_id` 则优先走编号模式。

### 计划存储与清理

- 目录默认 `<项目根>/data/plans`（本地 `python app.py`）或容器内
  `/app/data/plans`（Compose 命名卷 `coldstore-wifi-drill-plans`）；
  可用 `COLDSTORE_PLANS_DIR` / `PLAN_STORE_DIR` 覆盖。
- 每个编号一个 `<16hex>.json`，临时文件 + `os.replace` 原子写入；
  TTL 可用 `COLDSTORE_PLAN_TTL_SECONDS` / `PLAN_TTL_SECONDS` 调整（默认 900）。
- 每次初排保存、每次取回过期编号、应用启动时都会清理过期计划文件；
  清理只删除确已过期（或损坏）的记录，未过期编号在 15 分钟内绝不删除；
  释放的目录空间供后续初排写入新编号复用。
- `GET /api/health` 返回 `plan_store: {dir, ttl_seconds, active_plans}`；
  所有 `/api/` 响应带 `X-Server-Pid` 头，便于核对多 worker 取用。

## 测试与自测

```bash
# 单元/API 测试（47 项：引擎语义/最优性/API 契约 + 计划存储与编号薄请求）
pip install pytest flask gunicorn
python -m pytest tests/ -q

# 网页全链路自测（进程内 test client，43 项断言，含编号薄请求/双页/失效契约）
python scripts/selftest_web.py --inproc

# 对正在运行的服务做 HTTP 黑盒自测（43 项）
python app.py &
python scripts/selftest_web.py --base http://127.0.0.1:5000

# 计划编号生命周期黑盒（11 项；加 --expiry-check 对短 TTL 服务验真实过期）
python scripts/selftest_plan_flow.py --base http://127.0.0.1:5000
COLDSTORE_PLAN_TTL_SECONDS=2 COLDSTORE_PLANS_DIR=/tmp/plan-ttl-data \
  gunicorn -b 127.0.0.1:5003 -w 1 app:app &
python scripts/selftest_plan_flow.py --base http://127.0.0.1:5003 --expiry-check

# 真实 DOM 点击自测（需要 jsdom；41 项断言，会点击时间线 J1、校验薄请求体、
# 双页隔离，并在传入 --expiry-base 的短 TTL 服务上验证过期提示与时间线保留）
npm install jsdom            # 或把 jsdom 装到 /tmp/jsdomtest（脚本有回退路径）
node scripts/web_click_selftest.mjs --base http://127.0.0.1:5000 \
  --expiry-base http://127.0.0.1:5003
```

多 worker 共享与重启持久的手工核对：

```bash
# 两个 worker：同一个 plan_id 的续排会被不同 worker（看 X-Server-Pid）成功处理
COLDSTORE_PLANS_DIR=/tmp/plan-worker-data \
  gunicorn --bind 127.0.0.1:5001 --workers 2 app:app
# 建计划后连发多次 /api/reschedule {"plan_id":...,"assoc_id":"J1"}，
# 响应头 X-Server-Pid 应出现两个不同 PID，且全部 200 / on_time=8。

# 重启：在某目录建计划 → 杀掉 gunicorn → 同环境重启 → 用旧 plan_id 续排仍 200
```

## 目录结构

```
.
├── app.py                     # Flask 路由与应用工厂（/api/plan、/api/reschedule 双模式）
├── simengine.py               # 配置校验、DP 优化、逐秒仿真、失败续排
├── plan_store.py              # 固定长度计划编号的文件存储（TTL/原子写/清理/跨 worker 共享）
├── templates/index.html       # 演练页（Jinja + 注入示例配置 + 编号徽标）
├── static/css/styles.css       # 样式（响应式）
├── static/js/app.js           # 表单、渲染、薄请求续排、过期提示与时间线保留
├── tests/                     # pytest：引擎/API 契约/计划存储/编号流程
├── scripts/selftest_web.py    # HTTP/进程内网页自测（43 项）
├── scripts/selftest_plan_flow.py  # 计划编号生命周期黑盒（含真实过期）
├── scripts/web_click_selftest.mjs  # jsdom 真实点击/双页/过期 DOM 自测（41 项）
├── requirements.txt
├── Dockerfile
├── docker-compose.yml          # 2 worker + 计划数据命名卷 + TTL/目录环境变量
└── .dockerignore
```
