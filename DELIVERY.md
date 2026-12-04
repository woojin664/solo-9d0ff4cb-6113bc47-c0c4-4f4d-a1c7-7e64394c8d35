# 交付说明（第二轮）：慢网薄续排 · 计划编号 15 分钟有效 · 跨 worker/重启共享

> 本轮任务：冷库网速慢，值班员在演练页点选关联失败时，**续排只上传固定长度的
> 计划编号和所点的关联号**；初排**先保存当时的输入和接入序列，再发编号**；
> 即使两页都点了 `J1`，也各按自己的初排续算；每个编号从生成起**单独有效 15 分钟**，
> 期间两个 Gunicorn worker 都能取用，服务重启后也一样；**已取到计划的续排遇到
> 过期仍要算完**；清理过期计划、释放空间供后续初排复用；编号失效提示重新初排，
> 保存初排失败说明原因，两种情况都保留页上已有时间线；`/api/reschedule` 仍接受
> 旧版完整请求；用 Docker Compose 启动；交付前核对改动并在网页检查续排请求与
> 时间线，自测双页、重启和过期。
>
> 基线（首轮）能力：60 秒离散秒级 DP 最优初排、点选关联失败续排、Flask 页面、
> Dockerfile/compose、24 项 pytest 与两套网页自测，详见本文件末尾“基线说明”
> 与 `README.md`。本轮在其上完成上述编号化改造，**基线 24 项测试全部保持通过**。

## 一、需求 → 实现对照

| 任务要求 | 实现位置 | 验证 |
| --- | --- | --- |
| 续排只上传固定长度计划编号 + 关联号 | `static/js/app.js` `simulateFailure()` 请求体仅 `{plan_id, assoc_id}`；`app.py` 新增 token 模式；`plan_store.py` 编号为 16 位小写十六进制（`secrets.token_hex(8)`，定长、字符集可直接作文件名） | jsdom 断言请求体键严格为 `assoc_id,plan_id` 且 `plan_id` 与初排响应一致（41/41）；HTTP 黑盒 43/43 |
| 初排先保存输入与接入序列，再发编号 | `app.py::_create_plan`：先 `normalize_config`+`plan_initial` 得到 `joins`，再 `PlanStore.create(raw_config, joins)` 原子落盘，成功后响应才带 `plan_id`；保存失败返回 500 `code=plan_save_failed`，不发编号 | `tests/test_plan_api.py::test_plan_save_failure_returns_reason`；手工把存储目录指到文件触发 500 |
| 两页都点 J1，各按自己初排续算 | 每份初排一个独立编号文件，token 续排只按 `plan_id` 取该份 `config+joins`；前端每页各自持有 `currentPlanId` | pytest 同配置双编号隔离 + 不同配置（失败 t=14 vs 13、8 笔 vs 10 笔）隔离；jsdom 开两个 JSDOM 页面各点 J1，断言各自请求带自己的编号 |
| 编号单独有效 15 分钟 | `PlanStore` 默认 TTL `PLAN_TTL_SECONDS=900`，记录 `created_at/expires_at/ttl_seconds`，按编号独立计时；可用 `COLDSTORE_PLAN_TTL_SECONDS`/`PLAN_TTL_SECONDS` 覆盖 | 假时钟单测（10s TTL 到期）；真实 2s-TTL 服务 HTTP 过期 14/14；jsdom 过期 DOM 闭环 41/41 |
| 两个 Gunicorn worker 都能取用 | 记录为共享文件系统上的 JSON（默认 `/workspace/data/plans`，容器内 `/app/data/plans` + Compose 命名卷）；无进程内状态依赖；原子写 + 严格文件名 | `gunicorn -w 2`（PID 524/525）下同一编号 16 次续排全部 200，响应头 `X-Server-Pid` 显示两 worker 均处理过 |
| 服务重启后也一样 | 文件持久化；重启后新 `PlanStore` 实例直接读盘；Compose 命名卷跨容器重建保留 | 杀掉 gunicorn master 再同环境重启，用旧编号续排成功（见实测四） |
| 已取到计划的续排遇到过期仍要算完 | `store.get()` 成功即把 `config/joins` 载入内存 `StoredPlan`；随后 `reschedule_at` 不再查 TTL/不读文件；过期清理只删文件，不影响内存记录 | 单测 `test_expired_plan_loaded_in_memory_still_computes`（取回后时钟推进 60s 仍算出 8 笔/R8,R9） |
| 清理过期计划、空间供后续初排复用 | `cleanup_expired()` 删除过期/损坏 `<16hex>.json` 与残留 `.tmp`；在每次 `create` 后、每次 `get` 发现过期时、`create_app` 启动时执行；只删确已过期记录 | 单测清理计数与复用；真实服务上回拨一个文件过期时间，下一次 `/api/plan` 即删除它并写入新编号（33→33：删 1 增 1） |
| 编号失效提示重新初排，保留时间线 | 过期/不存在返回 400 + `code=plan_expired/plan_not_found` + 中文“请重新生成初排”；前端 `showPlanInvalid()` 显示原因与「↺ 重新生成初排」按钮；catch 中 `renderTimeline(lastResp)` 不清除已渲染时间线 | jsdom 过期场景断言错误框文案、重排按钮、61 行时间线与 3 个 J1 按钮仍在、点按钮后拿到新编号 |
| 保存初排失败说明原因，保留时间线 | `/api/plan` 保存异常返回 500 中文原因（目录/权限/磁盘）；前端 `runPlan` catch 显示 `err.message`，若已有 `lastResp` 则 `renderAll(lastResp)` 原样保留旧时间线 | 代码路径 + 500 契约测试；前端逻辑经 jsdom/代码审查 |
| `/api/reschedule` 仍接受旧版完整请求 | 同一路由双模式：有 `plan_id` 走编号；否则按 `{config,joins,assoc_id}` 无状态旧逻辑（原代码路径保留） | 原 `tests/test_api.py` 8 项全过；selftest_web 中旧版调用断言结果一致；plan_flow 11/11 含旧版 |
| Docker Compose 启动 | 更新 `Dockerfile`（拷贝 `plan_store.py`、建 `/app/data/plans`）与 `docker-compose.yml`（环境变量 + 命名卷 `coldstore-wifi-drill-plans`，gunicorn 2 worker 不变） | compose YAML 解析通过；启动命令等价物已用 gunicorn 23.0.0 实跑（沙箱无 docker，见第六节） |
| 交付前核对 + 网页检查请求与时间线 + 自测双页/重启/过期 | 全量 pytest、两套 Python 自测、jsdom 41 项、真实 gunicorn 双 worker、重启、短 TTL 过期均在本环境实跑 | 见第三节实测结果 |

## 二、实现内容

### 1. 新增 `plan_store.py`（416 行，纯标准库）

- `PlanStore(directory=None, ttl_seconds=None, clock=time.time)`：目录解析顺序为
  构造参数 → `COLDSTORE_PLANS_DIR`/`PLAN_STORE_DIR` → `<项目根>/data/plans`；
  TTL 解析顺序为构造参数 → `COLDSTORE_PLAN_TTL_SECONDS`/`PLAN_TTL_SECONDS`/
  `PLAN_TTL` → 常量 `PLAN_TTL_SECONDS=900`。时钟可注入（测试假时钟），
  且每次经 `time.time()` 模块属性调用，便于 monkeypatch。
- 编号 `generate_plan_id()` = `secrets.token_hex(8)`，**固定 16 位小写十六进制**；
  读取时用锚定正则 `^[0-9a-f]{16}$` 校验，非法输入抛 `PlanNotFound`，
  绝不把用户输入拼进文件路径（防路径穿越）。
- `create(config, joins)`：生成编号 → 写记录
  `{schema:"coldstore-plan/1", plan_id, created_at, ttl_seconds, expires_at,
  config(原始请求体), joins(初排 joins)}` → 写 `.<id>.json.<pid>.<tid>.tmp`、
  `flush+fsync`、`os.replace` 原子改名、best-effort fsync 目录；碰撞重试；
  IO 错误包装为 `PlanStoreError`（中文原因，含目录与修复建议）并清理临时文件；
  成功后 best-effort 触发 `cleanup_expired()`。
- `get(plan_id)`：读盘解析；到期判定以记录 `expires_at` 与
  `文件 mtime + ttl` 的较早者为准（回拨文件时间也能模拟过期）；
  过期则删除文件并抛 `PlanExpired(plan_id, created_at, expires_at, now)`；
  不存在抛 `PlanNotFound`；损坏/缺字段抛 `PlanStoreError`；
  成功返回不可变 `StoredPlan`（含内存中的 config/joins 与 `meta()`）。
- `cleanup_expired(now=None)`：扫描目录，删除过期/损坏的 `<16hex>.json` 与
  残留 `*.tmp`，返回删除数；单文件失败不影响其余。`count_active()`/
  `list_plan_ids()` 供健康检查与自测。
- 进程内 `threading.RLock` + 跨进程的原子替换/`unlink(missing_ok=True)`，
  保证 gunicorn 多 worker、多线程并发下不写坏、不互相阻塞。

### 2. `app.py`（250 行）

- `create_app(store: PlanStore | None = None)` 支持注入存储（测试用 `tmp_path`、
  短 TTL、假时钟）；默认 `PlanStore()`；存入 `app.extensions["plan_store"]`；
  启动时 best-effort 清理一轮过期计划。
- `GET /api/health` 增加 `plan_store:{dir,ttl_seconds,active_plans}`；
  所有 `/api/` 响应加 `X-Server-Pid: <os.getpid()>`（多 worker 核对用）。
- `POST /api/plan`（及别名 `POST /api/plans`）：校验/求解照旧；**先 `store.create`
  保存原始配置与 `result["joins"]`，再在响应里发放编号**。响应同时给
  `plan_id/plan_no/plan_number/plan_code/planId/planNo/planNumber/planCode/id`
  等等价键与 `ttl_seconds/created_at/expires_at`，后接完整初排结果。
  配置错误 400 `code=config_invalid`；计算异常 500；**保存失败 500
  `code=plan_save_failed` + 中文原因**。
- `POST /api/reschedule` 双模式：
  - 请求体含任一编号键（`plan_id` 主名 + 9 个别名）→ token 模式：
    `store.get` → 过期 400 `code=plan_expired`（文案带实际 TTL 与“请点击
    「生成最优初排」重新初排”）；不存在/非法 400 `code=plan_not_found`；
    存储故障 500；缺 `assoc_id` 400 `code=assoc_missing`；取回后用内存记录
    `normalize_config(stored.config)` + `reschedule_at(stored.joins, assoc_id)`，
    关联不存在等引擎 `ConfigError` 仍 400；响应回显 `plan_id` 与元信息 + 合并结果。
  - 无编号键 → 原旧版逻辑原样保留（`config`+`joins`+`assoc_id`，无状态）。
  - 若同时带编号与完整字段，优先编号模式。

### 3. 前端 `static/js/app.js`（634 行）

- 新增状态 `currentPlanId`、`planExpired`；`postJSON` 把 `status/code/data`
  挂到抛出的 Error 上。
- `runPlan()`：成功后保存 `data.plan_id`、重置失效标记、`renderAll` +
  `renderPlanMeta`（结果区编号徽标：完整 16 位编号、“15 分钟内有效，至 HH:MM:SS”、
  title 说明跨 worker/重启）；失败时 `showError(服务端原因)`，**若已有
  `lastResp` 则 `renderAll(lastResp)` 恢复/保留页上时间线**，首次加载无旧时间线
  时更新提示文案。
- `simulateFailure()`：守卫改为依赖 `lastResp` 与 `currentPlanId`；
  失效状态下点击直接弹重新初排提示；正常点击**只 POST `{plan_id, assoc_id}`**，
  提示语显示编号前 6 位与“服务端按本页初排续算”；成功渲染续排；
  捕获到 `plan_expired/plan_not_found`（或 404/410、文案匹配）时置
  `planExpired=true`、`showPlanInvalid()`（错误框含原因与
  `#errorReplanBtn` 一键重新初排）并 `renderTimeline(lastResp)` 恢复提示、
  **时间线 61 行与可点 J1 按钮原样保留**；其他错误同样 `showError` +
  `renderTimeline(lastResp)`。
- 其余渲染（统计/横幅/甘特/61 行时间线/两表/事件委托/转义）保持基线行为；
  续排后仍为单次点选流程。

### 4. 页面与样式

- `templates/index.html`：结果头部新增 `<span id="planMeta">` 编号徽标；
  规则说明新增 3 条（先保存再发编号/15 分钟与跨 worker 重启、薄请求与双页独立、
  两类失败均保留时间线）；页脚接口说明更新为双模式。
- `static/css/styles.css`：新增 `.plan-meta/.plan-id-code/.plan-ttl`
  胶囊徽标与 `.error-title/.error-text/.error-replan-btn` 样式，沿用现有配色。

### 5. 容器与忽略规则

- `Dockerfile`：`COPY simengine.py plan_store.py app.py ./`，
  `RUN mkdir -p /app/data/plans`；CMD 仍为
  `gunicorn --bind 0.0.0.0:5000 --workers 2 --timeout 30 app:app`。
- `docker-compose.yml`：服务增加
  `COLDSTORE_PLANS_DIR=/app/data/plans`、`COLDSTORE_PLAN_TTL_SECONDS=900`
  环境变量与命名卷 `coldstore-plans-data:/app/data`（卷名固定
  `coldstore-wifi-drill-plans`）；健康检查/重启策略/端口/TZ 不变。
- `.gitignore` 增加 `data/`（运行期计划不入库）；`.dockerignore` 增加
  `data/`、`__pycache__/`、`.pytest_cache/`。

### 6. 测试与自测脚本

- 新增 `tests/test_plan_store.py`（10 项）：编号定长/字符集/唯一性、
  写入-读回往返、**新实例模拟重启**、假时钟 TTL 过期与删文件、
  **取回后跨过期仍算完**、清理释放与新计划复用、保留未过期/删损坏、
  非法编号与路径穿越、坏目录 `PlanStoreError`、坏载荷。
- 新增 `tests/test_plan_api.py`（13 项）：响应编号契约与等价键、
  双编号定长互异、薄请求与旧版结果逐项一致、编号键别名、
  **同配置双页独立**、**不同配置按各自初排隔离**（A 失败 t=14/8 笔，
  B scan=assoc=1 时 J1 assoc_start=13、续排 10 笔全按时）、
  短 TTL 过期 400 `plan_expired` + 重新初排 + 清理 + 新编号闭环、
  未知/非法编号 `plan_not_found`、缺 assoc、保存失败 500 原因、
  旧版兼容、health 存储信息与 `X-Server-Pid`、`/api/plans` 别名。
- 更新 `scripts/selftest_web.py` 至 **43 项**（进程内与 HTTP 黑盒共用）：
  新增编号格式/元信息、第二页编号、薄请求续排、第二页独立续排、
  旧版兼容、未知/非法编号契约、前端薄请求代码标记。
- 新增 `scripts/selftest_plan_flow.py`：对运行服务做 11 项生命周期黑盒；
  `--expiry-check` 对短 TTL 服务做真实过期等待与重新初排闭环（14 项）。
- 重写 `scripts/web_click_selftest.mjs` 至 **41 项**：jsdom 加载真实页面与
  `app.js`，包装 fetch 记录请求体/响应；校验自动初排、编号徽标、
  **续排请求体严格只有 `plan_id+assoc_id` 且编号与初排响应一致**、
  点击 J1 全套续排 DOM、重置换号、表单校验；新增**两个 JSDOM 页面并发**
  双页隔离断言；新增 `--expiry-base` 场景：对 2s-TTL 服务等待过期后点击，
  断言错误框“已失效/重新初排”、重排按钮、**61 行时间线与 3 个 J1 按钮保留**、
  服务端 400 `plan_expired`、点按钮后新编号渲染且 J1 可再点。

## 三、实测结果（本环境实际执行）

环境：沙箱容器（uid 1001，无 Docker），系统 Python 3.11.2（无 pip/ensurepip，
用 pip wheel 引导到 `/tmp/pylibs`），安装 **Flask 3.1.3、pytest 9.2.0、
gunicorn 23.0.0、PyYAML**（均在 `requirements.txt` 版本范围内）；
Node v22.23.4 + jsdom 24（`/tmp/jsdomtest`）。工作目录 `/workspace`。

| 验证 | 命令 | 结果 |
| --- | --- | --- |
| 全量 pytest | `PYTHONPATH=/tmp/pylibs:/workspace python3 -m pytest tests/ -q` | **47 passed**（基线 24 + 新增 23；含 250 组 DP↔暴力对拍） |
| 网页自测进程内（最终代码） | `python3 scripts/selftest_web.py --inproc` | **43/43 PASS**，退出码 0 |
| 真实 Flask 服务 HTTP 黑盒（最终代码重启后） | 后台 `python3 /workspace/app.py`（:5000）→ `selftest_web.py --base http://127.0.0.1:5000` | **43/43 PASS** |
| 计划编号生命周期 HTTP | `selftest_plan_flow.py --base :5000` | **11/11 PASS** |
| 真实过期 HTTP（TTL=2s 服务 :5003） | `COLDSTORE_PLAN_TTL_SECONDS=2 COLDSTORE_PLANS_DIR=/tmp/plan-ttl-data gunicorn -b 127.0.0.1:5003 -w 1 app:app` → `selftest_plan_flow.py --base :5003 --expiry-check` | **14/14 PASS**：旧编号到期后 `400 code=plan_expired`，提示“…仅有效 2 秒。请点击「生成最优初排」…”，重新初排新编号续排 8/2 |
| 真实 DOM 点击 + 双页 + 过期 | `node scripts/web_click_selftest.mjs --base http://127.0.0.1:5000 --expiry-base http://127.0.0.1:5003` | **41/41 PASS，退出码 0**，无未捕获脚本异常；关键载荷实测 `{"plan_id":"a11f8e5cd4d28801","assoc_id":"J1"}`（仅两字段） |
| 双 Gunicorn worker 共享 | `COLDSTORE_PLANS_DIR=/tmp/plan-worker-data gunicorn -b 127.0.0.1:5001 --workers 2 app:app`（master 523 / worker 524,525） | 同一编号 `629c8fdc4939eeac` 的 **16 次薄续排全部 200、on_time=8、逾期 R8/R9**；`X-Server-Pid` 分布 525×12、524×4；10 次 health 两 PID 各 5；磁盘存在 `<pid>.json` |
| 重启持久 | :5002 单 worker + `/tmp/plan-restart-data`，建计划 `db0f565d1266de30` 后 SIGTERM 杀 master（542），同环境重启（master 544/worker 545） | 重启后用**旧编号**续排 `200`：failure_t=14、on_time=8、逾期 R8/R9；health `active_plans=1`；重启后新编号 `442757674c386c70` 正常 |
| 清理与空间复用（真实服务） | 把 `/workspace/data/plans/897040a417ed51ac.json` 的 `expires_at` 回拨为 0，再 `POST /api/plan` | 下次初排的清理删除该过期文件（33 个文件→删 1 增 1 仍 33），新编号 `fc7a3fa06bc0b282` 文件落盘且薄续排 8/2 |
| 语法/配置核对 | `python3 -m py_compile app.py plan_store.py simengine.py scripts/*.py`；`node --check static/js/app.js`；PyYAML 解析 compose | 全部通过；compose 服务/环境/卷结构正确；`requirements.txt` 仍为 Flask/gunicorn 范围 |

默认示例的业务结论在改造后完全不变（多套测试与自测反复断言）：
初排 **9/10 按时**、仅 `R8` 逾期，J1 为 12s 扫描、14–16s 关联 AP-B、17s 接通；
点 J1（失败时刻 f=14）薄请求续排后保留 R1–R7 原时刻，RS1 于 14s 起、19s 接通，
最终 **8/10 按时，逾期 R8、R9**。

## 四、网页检查要点（jsdom 真实加载 `templates/index.html` + `static/js/app.js`）

- 页面打开即自动 `POST /api/plan`，按时卡=9、逾期卡=1，编号徽标显示如
  `计划编号 a11f8e5cd4d28801 15 分钟内有效，至 07:30:17`。
- 点击时间线第一个 J1 关联按钮后，实际发出的请求体被脚本记录为
  `{"plan_id":"a11f8e5cd4d28801","assoc_id":"J1"}`——**不含 config/joins**；
  页面切换为“失败续排 · 自第 14s 重排”，统计 8/2/保留 7，横幅、R8+R9 逾期表、
  t=14 失败芯片、甘特 23.33% 处红标均正确，续排后无残留可点关联。
- 两个 jsdom 页面（page-A/page-B）同时自动初排得到不同编号，各自点 J1 后
  分别发出带**自己编号**的薄请求，均渲染 8/2 与保留 7。
- 对 2s-TTL 服务：等待过期后点 J1，错误框渲染“计划编号已失效 / …仅有效 2 秒…
  请点击「生成最优初排」…”与重排按钮；此时 `#timelineList .tl-row` 仍为 **61 行**、
  J1 关联按钮仍为 **3 个**（时间线保留）；服务端记录为 `400 plan_expired`；
  点错误框按钮后新编号 `8f32400616bfe0fc → fe155b40601c0e03` 渲染、J1 恢复可点。

## 五、改动文件清单（交付前核对）

新增：`plan_store.py`、`tests/test_plan_store.py`、`tests/test_plan_api.py`、
`scripts/selftest_plan_flow.py`。
修改：`app.py`、`static/js/app.js`、`templates/index.html`、
`static/css/styles.css`、`Dockerfile`、`docker-compose.yml`、`.gitignore`、
`.dockerignore`、`README.md`、`DELIVERY.md`、`scripts/selftest_web.py`、
`scripts/web_click_selftest.mjs`。
未改：`simengine.py`（调度/续排引擎原样复用）、`requirements.txt`、
`tests/test_engine.py`、`tests/test_api.py`、`tests/conftest.py`。
运行期目录 `data/plans/`（已被 `.gitignore` 忽略，内含本次自测产生的计划文件，
TTL 到期会被自动清理；容器内由命名卷承载）。

按协作约定**未执行 git commit**，全部成果在工作区。本轮验证用的后台服务
（:5000/:5001/:5003 及 :5002 重启实验进程）均已停止，5000–5003 端口已释放。

## 六、Docker Compose 情况（如实说明）

- `Dockerfile` 与 `docker-compose.yml` 已按本轮需求更新（计划存储目录、TTL 环境
  变量、命名卷、2 worker gunicorn、健康检查），YAML 已用 PyYAML 解析通过，
  Dockerfile 引用的 `plan_store.py`/`app.py`/`simengine.py`/`templates`/
  `static` 均存在，`requirements.txt` 依赖在本环境 PyPI 可达。
- **本沙箱仍然没有 Docker**：无 `docker`/`docker compose` 命令、无
  `/var/run/docker.sock` 与 dockerd，因此**未能实际执行 `docker compose up
  --build` 与镜像构建**。等价验证：容器 CMD 的同一入口形态
  `python3 -m gunicorn --bind ... --workers 2 app:app` 已用 requirements
  范围内的 **gunicorn 23.0.0 + Flask 3.1.3** 实际启动，并对其跑完双 worker
  共享、43 项 HTTP 自测等全部验证；应用仅依赖 Flask 与标准库，镜像内
  `pip install` 走 PyPI。唯一未端到端执行的是 `python:3.12-slim` 内的镜像
  构建与 compose 编排本身，建议在有 Docker 的目标机器首次执行
  `docker compose up --build` 时观察一次构建与卷初始化日志。

## 七、未完成项 / 已知边界

1. **未实际跑 Docker Compose 构建/启动**（沙箱无 Docker 守护进程）；配置与
   启动命令已做等价验证，目标机首跑请留意构建日志与命名卷权限（镜像以 root
   运行，`/app/data` 由命名卷挂载，可写）。
2. 本轮未重做 Playwright/Chromium 截图走查（首轮的浏览器缓存随 `/tmp` 清理
   已不在）；网页交互改由 jsdom 加载真实页面与真实 `app.js`、打真实 HTTP 服务
   完成 41 项断言（含请求体、DOM 保留、双页、过期闭环），并通过 `node --check`
   与全部 pytest；新增 CSS 类仅为徽标/错误按钮，未做像素级视觉核对。
3. 15 分钟 TTL 为真实墙钟时间；自动化过期验证通过环境变量把 TTL 调短（2s）、
   假时钟单测与回拨文件时间三种方式完成，生产默认 900s 未做 15 分钟实等。
4. 计划存储是**单宿主机/单容器共享文件系统**方案（满足“两个 worker、服务重启”
   与 Compose 命名卷场景）；若未来多机横向扩展，需换成 Redis/数据库等共享存储，
   `PlanStore` 接口已隔离，可替换实现。
5. 过期判定在请求取回时执行；任务要求的“已取到计划仍要算完”由内存对象保证，
   引擎计算本身为毫秒级，不存在长事务。
6. 沿用首轮边界：页面表单每个 AP 仍只有一个可用时段（引擎/API 已支持多区间）；
   失败演练为单次点选（续排后关联不再可点，提供重新初排）；模型为整数秒离散
   教学口径。
7. 未做 git commit（等待确认）；`data/` 运行期数据不入库。

## 八、复现命令（/workspace 下）

```bash
# 依赖（系统 Python 3.11 亦可；或用 python:3.12 容器）
python -m pip install -r requirements.txt pytest pyyaml   # 本环境装在 /tmp/pylibs 并用 PYTHONPATH 指向

# 全量测试（47 项）
PYTHONPATH=/tmp/pylibs:/workspace python3 -m pytest tests/ -q

# 网页自测（进程内 43 项）
PYTHONPATH=/tmp/pylibs:/workspace python3 scripts/selftest_web.py --inproc

# 启动服务并做 HTTP / DOM 自测
PYTHONPATH=/tmp/pylibs:/workspace python3 app.py &
PYTHONPATH=/tmp/pylibs:/workspace python3 scripts/selftest_web.py --base http://127.0.0.1:5000
PYTHONPATH=/tmp/pylibs:/workspace python3 scripts/selftest_plan_flow.py --base http://127.0.0.1:5000
node scripts/web_click_selftest.mjs --base http://127.0.0.1:5000

# 真实过期链路（短 TTL 服务）
COLDSTORE_PLAN_TTL_SECONDS=2 COLDSTORE_PLANS_DIR=/tmp/plan-ttl-data \
  PYTHONPATH=/tmp/pylibs:/workspace python3 -m gunicorn -b 127.0.0.1:5003 -w 1 app:app &
PYTHONPATH=/tmp/pylibs:/workspace python3 scripts/selftest_plan_flow.py \
  --base http://127.0.0.1:5003 --expiry-check
node scripts/web_click_selftest.mjs --base http://127.0.0.1:5000 \
  --expiry-base http://127.0.0.1:5003

# 容器交付（目标机器）
docker compose up --build        # http://localhost:5000
```

---

### 基线说明（首轮交付，仍全部有效）

首轮已实现：`simengine.py` 的配置归一化校验、闭区间多时段、扫描+关联接入序列
语义、字典序最优 DP 与 250 组暴力对拍、逐秒仿真、`reschedule_at()` 失败续排；
Flask 页面（表单/甘特/61 行时间线/两表/统计）、Dockerfile/compose、
24 项 pytest、34 项 Python 网页自测与 24 项 jsdom 点击自测（首轮数字；本轮脚本
已按新契约升级为 43/41 项并新增计划存储测试）。默认示例结论：初排 9/10
（R8 逾期），点 J1（f=14）续排后 8/10（R8、R9 逾期）。
