# 交付说明：冷库门 Wi-Fi 换点扫码逾期演练台

> 任务：Flask 演练页，录入两个 AP 可用时段、初始 AP、扫描/关联耗时、每笔扫码时刻与
> 送达期限；60 秒内按秒安排；接入先扫描后关联、两步结束时目标可用才接通、期间暂停
> 发单；已连 AP 可用时每秒最多发一笔、只发尚未逾期的最早待发记录；求按时笔数最多的
> 安排，列出时间线与逾期记录；在时间线上点选一次关联模拟失败，从该时刻重排并保留已
> 送达记录与时刻；Docker Compose 启动；交付前核对改动并在网页自测初排与失败续排。

## 一、实现内容

### 1. 调度引擎 `simengine.py`（纯 Python，无第三方依赖）

- **配置归一化与校验** `normalize_config()`：整数秒范围校验（时刻 0–60、耗时 1–60
  且扫描+关联 ≤ 60）、两个 AP、时段 `[start,end]` 闭区间（引擎/API 支持每 AP 多区间）、
  初始 AP 必须在两 AP 之中、记录编号唯一、最多 100 笔；非法输入抛 `ConfigError`。
- **时间语义**：整数秒 `t∈[0,60]`，时间线 61 行；AP 时段闭区间；记录在 `scan_time`
  到达队列；`deadline≥t` 才可发；送达时刻即发送秒；逾期记录剔除不补发。
- **接入序列建模**：`s` 开始 → 扫描 `scan_sec` 秒（行 `s..s+a-1`）→ 紧接着关联
  `assoc_sec` 秒（行 `s+a..s+a+b-1`）→ 完成时刻 `c=s+a+b`；在 `c` 判定目标 AP
  是否可用，可用才接通，最早 `c` 秒发单；接入块内不发单（但仍推进扫码到达/逾期）。
- **最优安排 DP** `optimize()`：状态 `(t, 连接 AP 或 None, 待发队列元组)`，记忆化
  递归；每状态枚举「本秒按规则服务/等待」与「开始接入到 AP1/AP2（任意合法开始秒）」；
  价值向量字典序最大化 `(按时数, −接入次数, −接入秒数, −送达时刻和)`，保证先最大化
  按时笔数，并列时少换点、少占用、早送达；随后按相同选项顺序重构出具体 `joins`。
- **逐秒仿真** `simulate()`：由给定 joins 生成 61 行时间线（scan/assoc/send/idle、
  完成事件、连接态、原因）、`delivered`、`overdue`、统计与可点选关联清单；校验接入
  序列不重叠。
- **失败续排** `reschedule_at()`：对当前计划中被点选的关联，以其**关联段第一秒**
  `f=assoc_start` 为失败时刻（扫描已完成、关联刚开始即失败、枪断开）；保留所有
  `delivered_at<f` 的记录与原送达时刻；以 `conn=None`、`t0=f` 和剩余队列调用 DP
  求后缀最优；合并「初排前缀行 + 续排后缀行」，在 `t=f` 行挂失败标记，返回合并
  时间线、最终送达/逾期、新有效 joins（旧已完成序列保留原 id，续排序列 `RS*`）。

### 2. Flask 服务 `app.py`

- `GET /` 渲染演练页（把 `DEFAULT_CONFIG` 以 JSON 注入页面，作为“恢复示例”单一数据源）。
- `GET /api/health`、`GET /api/defaults`。
- `POST /api/plan`：配置 → 最优初排完整结果；`POST /api/reschedule`：
  `{config, joins, assoc_id}` → 失败续排合并结果。
- 配置错误返回 400 与中文 `error`；未预期异常返回 500 并记日志；`app.json.ensure_ascii=False`。
- 应用工厂 `create_app()` 便于测试；`python app.py` 可直接起开发服务器。

### 3. 前端 `templates/index.html` + `static/css/styles.css` + `static/js/app.js`

- 左侧表单：扫描/关联耗时、两张 AP 卡片（名称、可用起止、初始 AP 单选）、
  动态扫码记录行（增删、自动编号 R1…）、生成/恢复示例按钮、内联错误框、规则说明。
- 右侧结果：6 个统计卡（按时/逾期/总数/失败前保留/接入次数/占用秒）、失败横幅、
  60 秒甘特总览（AP 时段带、扫描蓝块、关联橙块、发单绿点、失败红标、5 秒刻度、图例）、
  0–60s 逐秒时间线（关联行为原生 `<button>`，可键盘操作；显示动作/元信息/记录与
  接通/失败芯片）、逾期表与送达明细表。
- 交互：页面加载即用示例自动初排；事件委托处理时间线与甘特中关联块的点击 →
  `POST /api/reschedule` → 整体重渲染并滚动到横幅；续排后关联不可再次点击
  （需求为“点选一次”），提供「重新生成初排」；表单前后端双重校验；所有用户文本
  经 `escapeHtml`；无任何外部 CDN/字体/图片依赖，离线可用；含响应式布局。

### 4. 容器化

- `Dockerfile`（`python:3.12-slim`，先拷 requirements 利用层缓存，拷贝应用，
  gunicorn 2 worker 启动 `app:app`，内置 healthcheck）。
- `docker-compose.yml`（服务 `coldstore-wifi-drill`，端口 `5000:5000`，
  `restart: unless-stopped`，healthcheck，`TZ=Asia/Shanghai`）。
- `requirements.txt`（Flask、gunicorn）、`.dockerignore`、`.gitignore`。

### 5. 测试与自测脚本

- `tests/test_engine.py`：默认示例叙事断言、闭区间/边界/每秒一笔/FIFO 逾期跳过、
  接入暂停与结束时可用性、重叠拒绝、6 类非法配置、**250 组随机小规模配置上 DP 与
  独立无记忆暴力 DFS 对拍**、续排后缀最优性。
- `tests/test_api.py`：页面/静态资源/默认配置/初排/校验 400/续排完整流程/错误契约。
- `scripts/selftest_web.py`：按浏览器顺序的 34 项断言，支持 `--inproc` 与对真实
  运行服务的 HTTP 黑盒模式。
- `scripts/web_click_selftest.mjs`：jsdom 加载真实页面与 `app.js`，真实点击
  时间线 J1 关联按钮，校验 DOM 变化与请求载荷，再测重置与表单校验（24 项）。

## 二、默认示例的推演结论（页面开箱即见）

配置：扫描 2s + 关联 3s；初始 AP-A 可用 `[0,12]`；AP-B 可用 `[14,60]`；
10 笔记录（R1–R10，时刻/期限见 `simengine.DEFAULT_CONFIG`）。

- **最优初排**（DP，200 个缓存状态）：J1 在 `t=12` 开始切到 AP-B
  （扫描行 12–13；关联行 14–16；`t=17` 判定 AP-B 可用并接通）。
  送达：R1@0、R2@1、R3@2、R4@4、R5@6、R6@9、R7@11、R9@17（期限 18，余量 1s）、
  R10@18 —— **9/10 按时**；**R8**（13s 扫码、期限 16）在 `t=17` 被判定逾期。
- **点选 J1 关联（失败时刻 f=14）续排**：保留 R1–R7 共 7 笔及原送达时刻；
  断线后 RS1 从 14s 重新完整接入（扫描 14–15、关联 16–18、19s 接通）；
  R8 于 17s 逾期、R9 于 19s 错过 18s 期限逾期，R10@19 送达。
  合并结果 **8/10 按时，逾期 R8、R9**——直观展示“一次关联失败新增了 R9 逾期”。

## 三、实测结果（本环境实际执行）

环境：Linux 容器（uid 1001，无 root/sudo），系统 Python 3.11.2（无 pip/ensurepip，
经 get-pip 在 `/tmp/venv` 建虚拟环境安装 Flask 3.1.3、pytest 9.2.0；另按
`requirements.txt` 范围安装 gunicorn 23.0.0 做容器入口验证）；Node v22.23.4 +
jsdom 24（装在 `/tmp/jsdomtest`）；Playwright 1.65.2 + Chromium 159（自行下载
deb 补齐 libnss3/libatk 等 17 个系统库后可启动，仅用于截图走查）。

| 验证 | 命令 | 结果 |
| --- | --- | --- |
| 单元 + API 测试 | `/tmp/venv/bin/python -m pytest tests/ -q` | **24 passed**（含 250 组 DP↔暴力对拍，全部一致） |
| 网页自测（进程内） | `python scripts/selftest_web.py --inproc` | **34/34 PASS** |
| 真实 Flask 服务 HTTP 黑盒 | 后台 `python app.py`（:5000）后 `python scripts/selftest_web.py --base http://127.0.0.1:5000` | **34/34 PASS**，脚本退出码 0 |
| 真实 DOM 点击 | `node scripts/web_click_selftest.mjs --base http://127.0.0.1:5000` | **24/24 PASS**，退出码 0；覆盖自动初排、点击 J1、续排渲染/横幅/逾期表/甘特标记/请求体、重置、表单校验，无未捕获脚本异常 |
| 容器同款 WSGI 入口（Flask dev 栈） | `gunicorn --bind 127.0.0.1:5001 app:app`（gunicorn 27） | `/api/health` 200；`POST /api/plan` 返回 `ok=true on_time=9 overdue=1 rows=61` |
| 容器依赖范围终检 | 按 `requirements.txt` 装 **gunicorn 23.0.0** 起在 :5002，对其跑 `selftest_web.py --base ...:5002` | **34/34 PASS**（即 Docker CMD 的 `gunicorn app:app` 路径） |
| 真实浏览器视觉走查 | Playwright/Chromium 打开 :5001，初排与点击 J1 续排各截全页/区域图 | 页面无 console/page 错误；统计卡、甘特、61 行时间线、失败红标/横幅、两张表布局与配色正确（无头容器缺中文字体，截图里中文呈方块，真实浏览器/评测环境字体正常；中文文本已由 jsdom/HTTP 断言覆盖） |
| 静态契约 | 上述 HTTP 自测包含 `GET /`、`/static/js/app.js`、`/static/css/styles.css` | 均 200，首页含全部关键控件与接口标记；全部 Python 文件 `py_compile` 通过；`docker-compose.yml` YAML 解析通过 |

核对改动：交付前运行 `git status`/文件清单核对，新增文件为
`app.py simengine.py requirements.txt Dockerfile docker-compose.yml .dockerignore
.gitignore README.md DELIVERY.md templates/index.html static/css/styles.css
static/js/app.js tests/（2 个测试 + conftest） scripts/（2 个自测脚本）`；
Python 文件全部通过字节码编译；测试与自测在最终代码上复跑通过。

## 四、Docker Compose 情况（如实说明）

- `Dockerfile` 与 `docker-compose.yml` 已按生产习惯写好（gunicorn、健康检查、
  端口、重启策略、构建上下文忽略规则），在装有 Docker 的机器上执行
  `docker compose up --build` 即可在 <http://localhost:5000> 使用。
- **本沙箱没有 Docker**：`docker`/`docker compose` 命令不存在，无
  `/var/run/docker.sock` 与 dockerd，且访问 `registry-1.docker.io` 超时
  （PyPI 与 npm  registry 可达），因此**未能在本环境实际执行 `docker compose up`
  和镜像构建**。作为等价验证：Dockerfile 的启动命令 `gunicorn -b 0.0.0.0:5000
  app:app` 已用 `requirements.txt` 版本范围内的 gunicorn 23.0.0 实际启动，并对该
  进程跑完全部 34 项 HTTP 网页自测；应用仅依赖 Flask（本地实测 3.1.3），镜像内
  `pip install` 走 PyPI。唯一未做的是 `python:3.12-slim` 镜像内构建本身（本地
  验证用系统 Python 3.11）。此为当前唯一未能端到端执行的交付环节。

## 五、未完成项 / 已知边界

1. **未实际跑 Docker Compose**（环境无 Docker 守护进程且 Docker Hub 不可达）；
    compose/Dockerfile 未经真实构建验证，建议在目标机器首次 `docker compose up --build`
   时观察一次构建日志。
2. 页面上每个 AP 只提供**一个可用时段**表单；引擎与 API 已支持每 AP 多个区间，
   如需多时段 UI 可再加动态区间行。
3. 失败演练按需求实现为**单次点选**：续排后的时间线关联不再触发第二次失败
   （页面提供“重新生成初排”）；后端 `/api/reschedule` 本身无状态，可对任意当前
   joins 连续调用（jsdom 脚本覆盖了重置后再次初排）。
4. 模型是教学/演练口径的离散秒级抽象：未建模 Wi-Fi 重传/ DHCP / 信号强度渐变、
   扫码枪硬件扫码耗时与发单网络耗时（“扫描耗时”指接入流程中扫描目标 AP 的耗时，
   与每笔库存扫码时刻相互独立）、以及跨秒边界的亚秒行为；所有时刻为整数秒、
   时段为闭区间，已在页面规则与 README 写明。
5. 已用 Playwright/Chromium 做真实浏览器截图走查（初排/续排全页 + 时间线/甘特
   特写），无 JS 错误、布局与交互状态正确；该无头容器缺中文字体，截图内中文呈方块，
   不影响真实浏览器渲染（中文文本已由 jsdom 与 HTTP 断言逐项核对）。
6. 按协作约定**未执行 git commit**，全部成果保留在工作区未提交状态，等待确认后再提交。

## 六、复现命令（在 /workspace 下）

```bash
# 测试
python -m pytest tests/ -q
# 网页自测（二选一或都跑）
python scripts/selftest_web.py --inproc
python app.py &                 # 另开终端
python scripts/selftest_web.py --base http://127.0.0.1:5000
node scripts/web_click_selftest.mjs --base http://127.0.0.1:5000
# 容器交付
docker compose up --build       # 浏览器打开 http://localhost:5000
```
