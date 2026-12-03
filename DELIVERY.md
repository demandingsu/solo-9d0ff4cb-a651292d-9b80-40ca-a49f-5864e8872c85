# 交付报告：交换生抵认补修试算 API

> **第二轮（2026-12-03）新增「按组合编号撤回批错组合」能力**，完整报告见下方「第一部分」；
> 「第二部分」为 2026-12-02 第一轮试算/确认闭环的交付报告原文，仍然有效（24 个测试中 17 个为第一轮用例，全部未改且通过）。

---

# 第一部分：组合撤回交付报告（2026-12-03）

工作区：`/workspace`（git 分支 `main`，归档基线提交 `0f17259`；本轮改动全部在工作区，**未提交 git**，按约定等明确指令再提交）。

## R1. 需求逐条对照

| 题面要求 | 落地方式 | 状态 / 证据 |
|---|---|---|
| 给教务加 API，**按组合编号撤回** | `POST /api/combos/{combo_id}/revoke`（body 可选 `reason`/`operator`）；另加 `GET /api/combos/{id}/revocation` 与 `GET /api/revocations`；路由在 `app/routers/revocations.py`，已出现在 `/openapi.json`（共 15 个路径）与 `/docs` 标签「组合撤回（教务）」 | ✅ 真实 HTTP 实测 200 |
| 查到撤回时受影响的**学号、必修课和原确认批次** | 撤回事务内把 `recognitions WHERE combo_id=?` 快照入新表 `revocation_affected`（`student_id/student_name`、`required_course_id/required_code/required_name`、`batch_id`、`confirmed_at`），另有 `revocation_affected_records` 冻结释放的记录；响应 `roster[]` 即名单 | ✅ 演示中 C21 名单 3 行，含 S2026001/2/3、R2 工程数学、三个原批次号 |
| **重复撤回仍查到同一份名单** | `combo_revocations.combo_id UNIQUE`；首次撤回即冻结名单且随后删除原 recognitions；重复 POST/GET 直接返回同一 `revocation_id` 与同一 roster（`already_revoked=true`），不重新快照 | ✅ 演示两次 POST + 一次 GET 名单签名完全一致；测试 `test_revoke_freezes_...`、`test_revoked_combo_blocked_...` |
| 撤回后**目录排除**该组合 | `catalog()` 把撤回组合移出 `required_courses[].combos`（R2 只剩 C22/C23，有效组合 14→13），另在顶层 `revoked_combos`/`revoked_combo_ids` 留痕 | ✅ 测试 + 演示断言 |
| 撤回后**新试算排除**该组合 | `fetch_combo_defs()` 默认过滤撤回组合，`state_for_planning().options_by_req` 不再生成该选项；显式暂选撤回组合时校验报 `COMBO_REVOKED`，试算响应 `creation_errors` 带码、`with_tentative=null`；指纹纳入撤回集合，旧试算 `stale=true` | ✅ `test_planning_options_exclude_revoked_combo` 等 |
| **直接确认**拒绝它 | `validate_selections()` 对撤回组合追加 `COMBO_REVOKED` 错误 → `POST /api/confirmations` 返回 409 `BATCH_INVALID`，整批不写入 | ✅ 演示 + 测试 |
| **凭旧试算单确认**拒绝它 | `confirm_trial()` 一律重新校验（不复用快照）→ `COMBO_REVOKED` → 409 且试算置 `conflict`；`GET /api/trials/{id}` 的 `live_check.errors` 同步可见 | ✅ 演示中 S2026004 旧单 `T-...` 被拒并置 conflict |
| **只作废用到该组合的抵认**，释放占用修课记录；**原批次其他抵认照常有效** | 事务内仅 `DELETE ... WHERE combo_id=?` 删该组合 recognition 及其 `recognition_records` 链接（解除 `UNIQUE(record_id)` 占用；`student_records` 记录本身保留）。同批次其他 combo 的 recognition 不在子查询范围 | ✅ 演示构造 S2026001 批次 `[R2→C21, R6→C61]`：撤回后 `{R3:C31 种子, R6:C61 同批存活}`，R6 的 POL-EXT-01 仍被占用（删除记录 → 409 RECORD_IN_USE）；C21 释放的 MATH-EXT-01 随后被 R1→C11 重新占用 |
| 撤回生效时**已经落账**的相关抵认纳入名单 | 名单快照与删除在同一事务、快照先于删除；任何在撤回提交前已落账的 C21 抵认（含并发确认先提交的）都被快照并作废 | ✅ 多线程压测 60 轮「确认先拿锁」全部出现 roster=2（预置 S2026002 + 新确认 S2026001） |
| **尚未落账的确认批次只要含该组合，就一项也不写入** | 三道防线：① 校验期 `COMBO_REVOKED`；② `apply_batch` 在 `BEGIN IMMEDIATE` 写事务内、拿到写锁后再查撤回表的守卫；③ SQLite 唯一约束兜底。撤回与确认写事务在 `BEGIN IMMEDIATE` 串行化 | ✅ TOCTOU 确定性测试 + 12 轮 pytest 交错 + 120 轮独立线程压测，全部满足不变量（见 R3） |
| **撤回失败时目录、抵认、占用和名单保持原状** | 撤回全流程在一个 `immediate_tx` 中（建单/快照/名单明细/删除/计数），异常即 `rollback`；`sqlite3.Error` 统一转 500 `REVOCATION_FAILED` | ✅ 故障注入测试 monkeypatch 在删除步骤抛 `RuntimeError`，断言撤回单/名单/明细 0 行、C21 recognitions 与占用链接各 1 条、目录仍含 C21、占用映射仍为 C21，HTTP 视角同样原状 |
| **Docker Compose 启动，在 /docs 演示撤回和改用释放记录** | `docker-compose.yml`/`Dockerfile` 无需改动（新代码在 `app/` 内、无新依赖）；README 第三节新增第 8 步 Swagger/curl 路径；`scripts/demo_revocation.py` 纯标准库全链路演示并归档 | ⚠️ 产物与等价实跑完成；**本沙箱无 Docker 守护进程且禁 user namespace，未能实跑 compose**（见 R5-1） |
| 交付前核对实际改动；自测确认与撤回交错；说明已实现/已验证/未完成 | 已用 `git archive HEAD` 基线与工作区逐文件 diff 核对（R4）；交错测试见 R3；本报告 R5 如实列余项 | ✅ 本文件 + README + 存档 |

## R2. 本轮新增/修改的文件（已与 HEAD 基线逐文件核对）

**新增（4 个）**

- `app/routers/revocations.py`（49 行）：3 个撤回路由，OpenAPI 标签「组合撤回（教务）」。
- `scripts/demo_revocation.py`（401 行）：撤回剧情端到端演示，56 条断言，纯标准库。
- `tests/test_revocation.py`（501 行）：7 个用例（名单冻结/选择性作废/复用释放记录、
  规划排除、三入口拒绝+混合批原子、404 与重置、故障注入回滚、TOCTOU 守卫、12 轮多线程竞争）。
- `docs/revocation-demo-run.txt`（199 行）：本轮真实 HTTP 演示输出存档（56 PASS / 0 FAIL，退出码 0）。

**修改（6 个）**

- `app/db.py`（+66）：新增 `combo_revocations`、`revocation_affected`、
  `revocation_affected_records` 三张表 DDL 与索引；新增 `immediate_tx()`
  （`BEGIN IMMEDIATE` 上下文管理器，异常回滚/正常提交）。
- `app/service.py`（+371/−15）：撤回映射与组合装载过滤、指纹纳入撤回集合、
  `validate_selections` 的 `COMBO_REVOKED`、`apply_batch` 写事务内撤回守卫与 IMMEDIATE、
  `confirm_trial` 守卫失败置 conflict、`revoke_combo/get_revocation/list_revocations/
  _revocation_roster/_delete_combo_recognitions`、`catalog()` 有效/撤回分区输出。
- `app/schemas.py`（+12）：`RevokeRequest{reason?, operator?}`。
- `app/seed.py`（+3）：`RESET_ORDER` 前置三张撤回表，`reset-demo` 连名单一并清空。
- `app/main.py`（+14/−2）：挂载撤回路由、OpenAPI 标签与说明、版本 1.0.0→1.1.0、根入口 key_endpoints。
- `README.md`（+82/−19）：能力概述、/docs 第 8 步撤回演示、API 表与错误码、数据模型、目录结构、复现命令。
- 另重新生成 `docs/demo-run.txt`（基线演示，33 断言）与 `docs/pytest-run.txt`（24 用例）。

**逐字节未改动、与归档基线一致**：`app/solver.py`、`app/errors.py`、`app/routers/api.py`、
`scripts/demo.py`、`tests/test_api.py`（17 用例原样通过）、`Dockerfile`、`docker-compose.yml`、
`requirements.txt`、`pytest.ini`、`.dockerignore`、`.gitignore`。

> git 状态说明：本环境的 git 索引把基线文件整体标记为 staged-delete、工作区文件显示为 untracked
> （平台归档方式所致，第一轮 DELIVERY 亦记载「改动均为新增文件，未提交」），故 `git diff HEAD`
> 会误显示纯删除；本轮改用 `git archive HEAD` 导出基线到 `/tmp/head-full` 后 `diff -rq` 核对，
> 差异文件恰为上述清单，无意外改动。

## R3. 已验证结果（均为本轮真实执行）

### R3.1 自动化测试：24 passed

命令：`PYTHONPATH=/tmp/pyhome/.local/lib/python3.11/site-packages python3 -m pytest tests/ -v`
结果：**24 passed**（原 17 + 新 7），存档 `docs/pytest-run.txt`。整套连跑 3 次结果一致；
并发用例单独连跑 5 次均通过（每次内部 12 轮线程交错）。

新 7 用例：
1. `test_revoke_freezes_roster_voids_only_combo_and_releases_records` — 3 名学生 C21 落账
   （S2026001 同批含 R6→C61）→ 撤回名单 3 条且字段/批次/释放记录精确；重复撤回同签名；
   目录 13 组合；S001 仅剩 `{R3:C31, R6:C61}` 且同批批次号不变；R6 记录删除仍 409；
   释放的 MATH-EXT-01 被 R1→C11 确认占用；事后名单不变。
2. `test_planning_options_exclude_revoked_combo` — 求解装载的 R2 选项无 C21。
3. `test_revoked_combo_blocked_in_trial_direct_confirm_and_old_slip` — 撤回前旧试算→撤回→
   GET stale+COMBO_REVOKED→确认 409 且 trial=conflict；直接确认 409；新试算内嵌错误无方案；
   夹带 C21 的混合批整批不写；其他组合 R4→C41 仍 201；重复撤回同空名单。
4. `test_revocation_404s_and_reset_clears` — 未知组合 404 `COMBO_NOT_FOUND`、
   未撤回查询 404 `REVOCATION_NOT_FOUND`；reset 后撤回单清空、目录恢复 14 组合、可再次撤回。
5. `test_revoke_failure_rolls_back_catalog_recognitions_occupancy_roster` — 故障注入回滚（R1 表四态核对）。
6. `test_toctou_confirm_validated_before_revocation_then_guard_rejects` — 确定性交错：
   校验通过→另一连接撤回提交→`apply_batch` 守卫抛 `BATCH_INVALID/COMBO_REVOKED`，S2026001 无写入。
7. `test_concurrent_confirm_and_revoke_serialize` — 12 轮真实线程 + Barrier 竞争，
   不变量：最终 C21 抵认 0 条、无孤儿占用链接、撤回单唯一、名单与结局一致
   （确认先提交→名单 2 条含 S2026001；撤回先提交→确认收 BATCH_INVALID+COMBO_REVOKED、名单 1 条）。

### R3.2 高强度交错压测（pytest 之外的独立脚本，各 60 轮）

- `/tmp/stress_race.py`（确认线程先完成校验、屏障后直接 `apply_batch`，制造最紧 TOCTOU 窗口）：
  60/60 确认先拿到写锁并提交 → 撤回全部把新确认纳入名单（`affected_count=2`）后作废；
  无残留、无孤儿链接、无错误。
- `/tmp/stress_race2.py`（屏障后双方走完整 `confirm_selections` vs `revoke_combo`，等价真实 HTTP 路径）：
  60/60 撤回先生效 → 确认被事务内守卫拒绝（`BATCH_INVALID`，errors 含 `COMBO_REVOKED`），
  名单均为预置 1 条；无任何脏写。
- 结论：`BEGIN IMMEDIATE` + 事务内复检使两种交错顺序都满足题面不变量。

### R3.3 真实 HTTP 全链路（容器等价启动）

沙箱无 Docker，改用 Dockerfile 同款启动命令在真实端口起服务：

```bash
PYTHONPATH=/tmp/pyhome/.local/lib/python3.11/site-packages \
DB_PATH=/tmp/gsb-container-sim/data/credit.db \
python3 -m uvicorn app.main:app --app-dir /workspace --host 0.0.0.0 --port 8000
# 启动日志：[startup] SQLite ready, seed counts: {... 'combos': 14 ...}；/health 200
```

- `python3 scripts/demo_revocation.py` → **退出码 0，56 PASS / 0 FAIL**，存档
  `docs/revocation-demo-run.txt`。关键实测片段：

  ```
  撤回单 RV-359C0F5D653B  组合 C21  撤回时间 2026-12-03 01:12:32  操作人 教务-王老师
  汇总：受影响抵认 3 条 / 学号 3 名 / 释放修课记录 3 条
    #1 学号 S2026001 林晓 | 必修课 R2 工程数学 | 组合 C21 高等数学单课抵认 | 原确认批次 B-069B2F5FE4CC | 释放记录 MATH-EXT-01(80h)
    #2 学号 S2026002 陈晨 | 必修课 R2 工程数学 | ... | 原确认批次 B-59920BC67803 | 释放记录 MATH-EXT-01(80h)
    #3 学号 S2026003 王婷 | 必修课 R2 工程数学 | ... | 原确认批次 B-3D73DFB62F86 | 释放记录 MATH-EXT-01(80h)
  目录 R2 可用组合仅剩 ['C22', 'C23']
  S2026001 最终抵认态：{'R3': 'C31', 'R6': 'C61', 'R1': 'C11', 'R2': 'C22'}
  方案合计：补修 56 学时 ... R1→C11 占用 ['MATH-EXT-01']（即撤回释放的记录）
  ```

- `python3 scripts/demo.py`（第一轮剧情，回归）→ **退出码 0，33 PASS / 0 FAIL**，
  重新存档 `docs/demo-run.txt`；+40 学时、旧试算 `RECORD_ALREADY_USED` 冲突、整批退回、
  16 条上限等原结论全部不变。
- 服务日志无 traceback / 500；两轮演示期间 HTTP 状态 tally：200×32、201×33、409×8（均为预期业务拒绝）、404×2。
- `GET /docs` 200 且页面含 Swagger 标识（演示脚本首条断言）；`GET /openapi.json` 列出全部 15 个路径，
  含 `/api/combos/{combo_id}/revoke`(POST)、`/api/combos/{combo_id}/revocation`(GET)、`/api/revocations`(GET)。

### R3.4 旧库升级与 Compose 配置核查

- 用 `git archive HEAD` 的**基线代码**在 `/tmp/oldbase` 建出不含撤回表的旧 schema 库
  `/tmp/upgrade/credit-old.db`（10 张旧表 + 2 条种子确认 `B-SEED-*`）；
  再用本轮新代码以 `DB_PATH` 指向该库在 8001 端口启动：lifespan `CREATE TABLE IF NOT EXISTS`
  自动补齐 3 张撤回表，种子幂等；随后确认 C21→撤回→名单 1 条→学生态只剩种子 R3，全链路正常。
  证明容器 `./data` 卷里的旧 `credit.db` 可平滑升级。
- `docker-compose.yml` 经 PyYAML 解析：服务 `credit-api`、`build.context=.`/`dockerfile=Dockerfile`、
  `8000:8000`、`DB_PATH=/data/credit.db`、卷 `./data:/data`、healthcheck 为 urllib 探 `/health`
  （与本轮 curl 验证的健康检查同款命令）。本轮未改 Compose/Dockerfile/依赖，镜像构建面无新增风险。

## R4. 关键实现口径（供验收复核）

1. **撤回是原子的状态迁移**：`combo_revocations` 行的存在即「已撤回」标记（`combos` 行保留不删，
   保证外键与溯源完整）；撤回单、名单快照、删除抵认/占用在同一个 `BEGIN IMMEDIATE` 事务。
2. **名单冻结而非实时视图**：`revocation_affected` 在删除前写入，重复撤回走幂等分支直接读它；
   名单是「撤回生效瞬间已落账抵认」的快照，之后该学生新的确认不会改写名单（测试与演示均复核）。
3. **交错安全**：确认路径的校验（只读）与写入（`apply_batch`）之间存在窗口；
   写事务开局即 `BEGIN IMMEDIATE` 取 RESERVED 锁并在锁内复查撤回表，与撤回事务串行；
   后到者受 `busy_timeout=5000` 保护等待，拿到锁后所见即最新已提交状态。
4. **影响面精确**：所有作废/释放语句都带 `combo_id=?`；`recognition_records` 删除只解除占用链接，
   `student_records` 修课记录不删，因此释放的记录可立即被其他组合/批次使用，且全局
   `UNIQUE(record_id)` 仍保证一条记录不会被两条确认同时占用。
5. **试算语义不变**：试算仍不写任何确认/占用；撤回只改变可选组合集合与复检结论，
   第一轮的 DP、56/96/40 数字与两个剧情全部保持。

## R5. 已实现 / 已验证 / 未完成（如实说明）

**已实现**：撤回 API（撤回/查询/列表）、冻结名单与幂等重复撤回、目录与新试算排除、
直接确认与旧试算确认拒绝（含混合批整批拒绝）、选择性作废与记录释放、同批次其他抵认保留、
失败全量回滚、确认/撤回交错的锁级防护、旧库自动升级、/docs 与 README 演示路径、
24 个自动化用例与两个可复跑演示脚本及输出存档。

**已验证**：24/24 pytest（连跑稳定）；撤回演示 56 断言、基线演示 33 断言均退出码 0；
7 个新用例含故障注入与多线程交错；另做 120 轮线程压测两种交错结局均无脏数据；
真实 uvicorn HTTP 全链路（容器 CMD 等价 + 模拟 /data 的 DB_PATH）；旧 schema 库升级实测；
Compose YAML/healthcheck 静态核查；服务日志无 500/traceback。

**未完成 / 限制**：

1. **未能在本沙箱实跑 `docker compose up --build`**：环境无 `docker`/`docker-compose`/`podman`
   二进制、无 `/var/run/docker.sock`、`unshare -Ur` 返回 Operation not permitted（无 user namespace）、
   当前 uid 1001 无 sudo 且 `/home/node` 不可写、apt 源无 docker 包。已做的等价验证：
   用 Dockerfile 的同一 `CMD`（`uvicorn app.main:app --host 0.0.0.0 --port 8000`）真实起服务、
   用 `DB_PATH` 指向全新目录模拟容器 `/data` 卷、跑通全部 HTTP 剧情与健康检查、PyYAML 校验 compose。
   **Docker 镜像实际构建（拉 python:3.11-slim 与 pip 依赖）仍需在有 Docker 的验收环境执行**；
   依赖未变（fastapi/uvicorn/pydantic 主流 wheel），Dockerfile 未改，预期一次通过。
2. **无鉴权/多角色/操作审计**：沿用第一轮「教务内网演示 API」定位；`operator`/`reason` 已随撤回单
   落库可溯源，但端点本身无认证授权，`/api/admin/reset-demo` 仍可清库；生产化前需加教务角色鉴权、
   审计日志并关闭/保护重置端点。
3. **撤回不可撤销**：本轮语义是「撤回生效 + 永久冻结名单」，被撤抵认行被删除（名单保留溯源）；
   若后续要求「误撤回后恢复原抵认」，需要新增恢复流程（可基于 `revocation_affected` 快照重建
   recognitions/recognition_records，但要重新核对记录占用与当前规则），当前未做。
4. **并发尺度**：SQLite 单文件 + IMMEDIATE 串行 + 5s busy timeout 对教务低频操作足够，
   压测无脏数据；未做操作队列/乐观锁重试 UI，超高并发写入仍会在锁等待超时时得到业务错误。
5. **Swagger UI 静态资源默认走 jsDelivr CDN**（第一轮已记载）：纯离线浏览器 /docs 的 JS/CSS
   可能加载不出，但 `/openapi.json` 与全部 API、两个演示脚本不受影响。
6. 本轮未执行 git commit（用户未要求）；交付物即工作区文件；验收方可直接 `docker compose up --build`
   或按 README 第二节本地起服务后运行两个演示脚本与 `pytest`。

## R6. 复现命令（本轮实测同款）

```bash
# 自动化测试（依赖：pip install -r requirements.txt pytest httpx；沙箱中装在 /tmp/pyhome 用户站点）
PYTHONPATH=/tmp/pyhome/.local/lib/python3.11/site-packages python3 -m pytest tests/ -v
# 起服务（验收环境直接 docker compose up --build 后访问 http://localhost:8000/docs）
DB_PATH=/tmp/gsb-container-sim/data/credit.db \
  python3 -m uvicorn app.main:app --app-dir /workspace --host 0.0.0.0 --port 8000
python3 scripts/demo_revocation.py     # 56 断言，退出码 0
python3 scripts/demo.py                # 33 断言，退出码 0（第一轮回归）
```

---

# 第二部分：第一轮交付报告（2026-12-02，原文保留）

交付时间：2026-12-02　工作区：`/workspace`（git 分支 `main`，基线提交 `1ebca78`，交付改动均为新增文件，未提交）

## 1. 需求对照与做成的功能

| 需求 | 落地方式 | 状态 |
|---|---|---|
| 用 FastAPI 做 API | FastAPI 应用 `app/main.py`，12 个路由，自动生成 OpenAPI 与 `/docs` Swagger UI | ✅ 实测 |
| SQLite 存必修学时 | `required_courses.required_hours`（6 门必修，96/80/64/64/80/48） | ✅ |
| 存各门认可的外校课组合 | `combos` + `combo_items`（6 门必修共 14 个组合，构件来自 20 个外校课程目录） | ✅ |
| 存该生已修记录，最多 16 条 | `student_records`，应用层 `RECORD_LIMIT` 强制 + 测试；种子学生 8 条、5 条 | ✅ 实测第 17 条被拒 |
| 每门必修只认一个组合 | `recognitions UNIQUE(student_id, required_course_id)` + 校验 `REQUIRED_ALREADY_CONFIRMED` | ✅ |
| 每条外校记录只用一次 | `recognition_records UNIQUE(record_id)` + 校验 `RECORD_ALREADY_USED`/批内 `RECORD_CONFLICT_IN_BATCH` | ✅ |
| 试算沿用已确认抵认 | 已确认项作为锁定项先占用记录与学时，两份方案都在其上优化 | ✅ 输出中可见 `[已确认] R3→C31` |
| 比较有无老师暂选的各自最省补修清单与学时差 | `POST /api/trials` 返回 `baseline`、`with_tentative` 两份完整 plan（含 `makeup_list`）与 `comparison.delta_makeup_hours`、逐课差异 | ✅ 56 vs 96，Δ+40 |
| 试算不占记录 | 试算只读 + 写 `trials` 快照表；不写 `recognitions/recognition_records`；实测试算后确认态不变、重复试算结论一致 | ✅ 测试 + 演示 |
| 合规暂选即使增加补修也能确认 | 确认只校验合规（组合归属、记录存在、占用/冲突），不校验最优性；+40 的暂选成功确认 | ✅ 实测 201 |
| 确认按当前记录核对，一项无效整批退回，原有确认照旧 | `validate_selections` 实时查库；`apply_batch` 单事务插入；失败抛 409 `BATCH_INVALID` 且不插入；旧试算置 `conflict` | ✅ 两个场景实测 |
| Docker Compose 启动，/docs 演示 | `Dockerfile`（python:3.11-slim + uvicorn，含 HEALTHCHECK）、`docker-compose.yml`（端口 8000、`./data:/data` 卷、健康检查） | ⚠️ 产物完成并静态/等价验证；交付沙箱无 Docker 守护进程，未能实跑 compose（见第 4 节） |
| 交付前查看实际改动 | 已执行 `git status`/文件树/日志审查；全部源码与测试在工作区 | ✅ |
| 试一次「暂选导致多补课」 | 场景一，真实 HTTP 全链路 | ✅ 见 2.1 |
| 试一次「旧试算遇到冲突」 | 场景二，真实 HTTP 全链路 | ✅ 见 2.2 |

附加能力：学生/记录增删、目录查询、旧试算快照与 `live_check` 指纹复检（`stale`）、
直接整批确认端点、演示数据一键重置、统一错误体、17 个 pytest 用例、纯标准库演示脚本。

## 2. 实测结果（均为本轮真实执行输出）

### 2.0 自动化测试

命令：`/tmp/gsb-venv/bin/python -m pytest tests/ -v`
结果：**17 passed**（存档 `docs/pytest-run.txt`），覆盖：
健康检查与 /docs、种子形态、场景一精确数字（56/96/40）、空试算、试算不占记录、
更差暂选可确认与重复确认拒绝、混合批次原子回退、批内记录冲突、组合错配/缺记录、
旧试算冲突全链路、状态未变旧试算仍可确认、16 条上限与重复、未知外校代码、
已占用记录禁删、重置恢复、求解器全局最优单元测试。

### 2.1 场景一：暂选导致多补课（真实服务 + `scripts/demo.py`，存档 `docs/demo-run.txt`，断言全过，退出码 0）

数据（S2026001 林晓，8 条外校记录，已有种子确认 R3 大学英语→C31 占用 ENG-EXT-01）：

- R1 高等数学A（必修 96）：C11={MATH-EXT-01 80h}→补 16；C12={MATH-EXT-01+MATH-EXT-02}→全覆盖
- R2 工程数学（必修 80）：C21={MATH-EXT-01 80h}→**恰好全覆盖（老师想暂选的）**；C22={MATH-EXT-02 40h}→补 40
- 两条数学记录在 R1/R2 的组合间构成争抢。

**无暂选的全局最省方案（DP 精确解，56 学时）：**

| 必修 | 选择 | 抵认 | 补修 |
|---|---|---|---|
| R1 高等数学A | C11（用 MATH-EXT-01） | 80 | **16** |
| R2 工程数学 | C22（用 MATH-EXT-02） | 40 | **40** |
| R3 大学英语 | C31（已确认锁定） | 64 | 0 |
| R4 程序设计基础 | C42（CS-01+CS-02） | 64 | 0 |
| R5 大学物理 | C51 | 80 | 0 |
| R6 思政 | C61 | 48 | 0 |
| **合计** | | 376/432 | **56** |

**老师暂选 R2→C21（强制占用 MATH-EXT-01）后：** R1 的 C11/C12 都因记录冲突不可选，只能不抵认全补 96；
R2 自身补 0。合计 **96 学时**。

```
学时差：带暂选 96 - 基线 56 = +40 学时
课程差异 R1 高等数学A：C11 补修 16 → 无组合 补修 96 (Δ+80)
课程差异 R2 工程数学：C22 补修 40 → C21 补修 0 (Δ-40)
[PASS] 基线最省补修 = 56 学时
[PASS] 带暂选补修 = 96 学时
[PASS] 学时差 = +40（暂选导致多补 40 学时）
[PASS] 标记 tentative_causes_more=true
```

该暂选合规（组合属于 R2、记录存在且未被确认占用、批内无冲突），
`POST /api/trials/T-E2959943FB3A/confirm` → **201**，批次 `B-5BD6BA0D42C8`，
确认后学生抵认态 `{R3:C31, R2:C21}`；再次确认同一试算 → 409 `TRIAL_ALREADY_CONFIRMED`。
试算之后、确认之前查询，确认态始终只有 R3，证明**试算不占记录**。

### 2.2 场景二：旧试算遇到冲突（同一次演示运行）

S2026002 陈晨（5 条记录，种子确认 R3→C31）：

1. `POST /api/trials` 暂选 `R1→C12`（需 MATH-EXT-01 + MATH-EXT-02）→ 201，旧试算 `T-D1ED235E9A48`，
   创建时 `live_check.valid=true`（该试算自身对比：基线 120、带暂选 144、Δ+24）。
2. 事后 `POST /api/confirmations` 提交 `R2→C21`（只引用 MATH-EXT-01）→ 201，
   该记录被新确认正式占用。
3. `GET /api/trials/T-D1ED235E9A48`：
   `stale=True`（指纹 `eb212d3ca1fccc73 → 1b12460b424642cc`）、`valid=False`，
   预检错误 `[RECORD_ALREADY_USED] 外校记录 MATH-EXT-01 已被确认抵认 R2→C21 占用`。
4. `POST /api/trials/T-D1ED235E9A48/confirm` → **HTTP 409 `BATCH_INVALID`**，
   `details.errors=[RECORD_ALREADY_USED]`，响应带旧试算 id 与 `existing_confirmations`；
   试算单状态置为 `conflict`。
5. 再查学生：确认态为 `{R3:C31（种子原有）, R2:C21（期间新批）}`，
   **旧试算的 R1→C12 未写入**——整批退回、原有确认照旧得到验证。

### 2.3 原子退回与上限的附加实测

- S2026001 混合批 `[R1→C11（MATH-EXT-01 已被 R2 占用，无效）, R4→C41（合法）]`
  → 409 `BATCH_INVALID`，错误码 `RECORD_ALREADY_USED`；回查确认态仍为 `{R3:C31, R2:C21}`，
  **合法的 R4 也未写入**（整批原子）。
- 新学生 S900001：连续加 15 条 → 重复代码 `ART-EXT-01` 被 409 `RECORD_DUPLICATE`；
  第 16 条（PHY-EXT-01）201；第 17 条（PHY-EXT-02）→ 409 `RECORD_LIMIT`
  「每名学生最多 16 条外校修课记录，该生已有 16 条」。
- 服务运行日志（uvicorn）全程无 traceback / 500；容器 HEALTHCHECK 同款命令实测退出码 0；
  以 `DB_PATH=/tmp/gsb-docker-sim/data/credit.db` 按容器方式启动（8001 端口），
  自动建目录、建表、播种成功（2 学生各 8/5 条记录、各 1 条种子确认）。
- 演示脚本总计 30+ 条断言全部 PASS，进程退出码 0。

### 2.4 静态与配置核查

- `docker-compose.yml` 通过 PyYAML 解析：服务 `credit-api`、`build .`、端口 `8000:8000`、
  `DB_PATH=/data/credit.db`、卷 `./data:/data`、healthcheck 齐全。
- `GET /docs` 返回 200 且页面含 Swagger 标识；`GET /openapi.json` 列出全部 12 个路径。
- 交付文件树（除 `.git`、缓存与被忽略的 `data/*.db`）：
  `Dockerfile  docker-compose.yml  requirements.txt  pytest.ini  README.md  DELIVERY.md
  .dockerignore  .gitignore  app/（7 个模块）  app/routers/api.py  scripts/demo.py
  tests/test_api.py  docs/demo-run.txt  docs/pytest-run.txt`。

## 3. 怎么复现

```bash
# 有 Docker 的环境（验收推荐）
docker compose up --build
# 浏览器打开 http://localhost:8000/docs，按 README 第三节点击；或另开终端：
python3 scripts/demo.py            # 自动重置并跑完两个规定场景，退出码 0

# 无 Docker 的环境（本轮实测方式）
python3 -m venv /tmp/gsb-venv && /tmp/gsb-venv/bin/pip install -r requirements.txt \
  pytest httpx
/tmp/gsb-venv/bin/python -m uvicorn app.main:app --app-dir /workspace --port 8000 &
python3 scripts/demo.py
/tmp/gsb-venv/bin/python -m pytest tests/ -v
```

## 4. 余项与已知限制（如实说明）

1. **未在本沙箱实跑 Docker Compose**：环境内没有 `docker`/`podman` 二进制、
   没有 `/var/run/docker.sock`，且 `unshare -Ur` 被拒（无 user namespace），
   无法启动容器守护进程。已做的等价验证：① 用 Dockerfile 同一启动命令
   `uvicorn app.main:app --host 0.0.0.0 --port 8000`（本地以 127.0.0.1）真实起服务；
   ② 用 `DB_PATH` 指向全新路径模拟容器内 `/data` 初始化与播种；
   ③ 校验 compose YAML 与 healthcheck 命令；④ 全部 API 剧情经真实 HTTP 验证。
   Docker 构建本身（`pip install` 拉取基础镜像与依赖）需在有 Docker 的验收环境执行；
   依赖均为 PyPI 主流 wheel，Dockerfile 为标准写法，预期一次通过。
2. **学时口径是显式建模选择**：当前把「组合抵认」按记录学时合计、必修学时封顶，
   补修量=学时缺口（因此能输出学时差与补修学时清单）。若教务口径是「整门必修要么认要么不认」，
   只需把 `solver.make_option` 中的 `makeup_hours` 改为 `0`（覆盖）或 `required_hours`
   （不覆盖），DP、API、确认流程均不变。
3. **Swagger UI 静态资源默认走 jsDelivr CDN**（FastAPI 默认行为）：
   纯离线浏览器打开 `/docs` 时交互界面的 JS/CSS 可能加载不出，但 `/openapi.json` 与
   所有 API 不受影响，`scripts/demo.py` 与 curl 可完整演示；如需完全离线可再加
   `swagger-ui-dist` 本地挂载（当前未做，避免引入额外打包复杂度）。
4. **无鉴权/多用户**：按题面做的是教务内网演示 API；`/api/admin/reset-demo` 可清空数据，
   生产化前应加认证与角色（教务确认权限）、操作审计，并把重置端点关掉或加权限。
5. **并发确认**：单进程 SQLite + 校验后事务 + 唯一约束兜底；高并发下两个批次同时确认
   同一记录时，败者会收到 409 `BATCH_CONFLICT`（整批回滚），不会产生脏数据，
   但未做队列化/乐观锁重试；对选课季教务老师低频操作足够。
6. **记录与组合按外校课程代码精确匹配**，且同一学生同一 `ext_code` 仅一条记录
   （归一化成绩单）；若需要同一外校课多次修读/多学期多条，可放宽唯一约束并在
   组合解析中增加选择规则（当前 16 条上限仍由计数保证）。
7. 演示库在实测后已调用重置接口回到种子态；交付工作区中的 `data/credit.db`
   为本地运行产物且被 `.gitignore` 忽略，容器首次启动（或删除该文件）会自动重建播种。

## 5. 结论

题面要求的核心闭环已全部实现并经真实 HTTP 与自动化测试双重验证：
**试算（不占记录、沿用已确认、双方案最省清单 + 学时差）→ 老师更差但合规的暂选可确认
→ 确认时按当前记录整批核对、一项无效全批退回且原有确认照旧 → 旧试算冲突可被检出并拒绝**；
两个指定剧情均按预期产生 `+40 学时` 的多补课结论与 `409 RECORD_ALREADY_USED` 的旧试算冲突。
