# 交换生返校选课 · 外校抵认与补修试算 API

教务老师在交换生返校选课前，用本服务回答一个问题：**指定几项外校课抵认（老师暂选组合）后，学生会多补多少学时的课？**

- FastAPI + SQLite（标准库 `sqlite3`，无额外数据库服务）
- 数据：必修学时、每门必修认可的外校课组合（可多候选）、学生已修外校记录（**每生最多 16 条**）
- 规则：**每门必修只认一个组合；每条外校修课记录只用一次**
- **组合撤回（教务）**：批错的组合若已用于整届学生，`POST /api/combos/{combo_id}/revoke` 按组合编号撤回；
  单事务冻结「撤回时受影响的学号 / 必修课 / 原确认批次」名单，作废该组合的全部已落账抵认、
  释放占用的修课记录；**原批次里其他抵认照常有效**；重复撤回幂等返回同一份名单
- 撤回后：**目录与新试算排除该组合，直接确认与凭旧试算单确认一律拒绝**（`COMBO_REVOKED`，整批不写入）；
  撤回与确认交错时由 `BEGIN IMMEDIATE` 写锁 + 事务内守卫保证不写入已撤回组合
- 试算沿用已确认抵认，对比「无老师暂选」与「带老师暂选」两种情形下**最省学时的补修清单与学时差**
- **试算不占用记录**；合规的暂选即使增加补修学时也能确认
- 确认时按当前记录重新核对：**一批中一项无效即整批退回，原有确认照旧**（单事务 + 唯一约束兜底）
- 启动后在 <http://localhost:8000/docs> 使用 Swagger UI 演示（撤回剧情见第三节第 8 步与 `scripts/demo_revocation.py`）

## 一、用 Docker Compose 启动（推荐）

```bash
docker compose up --build
# 首次启动自动建表并播种演示数据
# API 文档：http://localhost:8000/docs
# 健康检查：http://localhost:8000/health
```

- 数据库文件在容器内 `/data/credit.db`，通过卷挂载到宿主机 `./data/credit.db`，重建容器数据不丢。
- 停止：`docker compose down`（加 `-v` 不影响 `./data` 绑定卷；删库可直接删 `./data/credit.db` 后重启）。

> 本仓库在构建/交付沙箱中没有 Docker 守护进程（无 `docker` 二进制、无 `/var/run/docker.sock`，
> 且禁用了 unprivileged user namespace，非 root 无法起容器），因此两轮交付均未能在沙箱内实际执行
> `docker compose up`；已用与容器 `CMD` 完全相同的
> `uvicorn app.main:app --host 0.0.0.0 --port 8000`（另以 `DB_PATH=/tmp/.../data/credit.db`
> 模拟容器内 `/data` 卷）启动真实 HTTP 服务，跑通全部剧情（含撤回与确认交错的 60 轮线程压测），
> 并校验 `docker-compose.yml` YAML 与 healthcheck 命令。详见 `DELIVERY.md` 的实测与余项。

## 二、本地开发运行（无 Docker 时）

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000     # 等价于容器 CMD
# 或：DB_PATH=./data/credit.db uvicorn app.main:app --reload
```

跑自动化测试（需 `pytest`、`httpx`）：

```bash
pip install pytest httpx
python -m pytest tests/ -v
```

跑端到端演示脚本（**纯标准库**，系统 `python3` 即可，要求服务已在 8000 端口）：

```bash
python3 scripts/demo.py                 # 第一/二轮基线剧情：+40 学时、旧试算冲突、整批退回、16 条上限
python3 scripts/demo.py http://localhost:8000
python3 scripts/demo_revocation.py      # 组合撤回剧情：撤回 C21 → 冻结名单 → 各入口拒绝 → 改用释放记录
python3 scripts/demo_revocation.py http://localhost:8000
```

脚本开头会调用 `POST /api/admin/reset-demo` 把数据重置为标准种子，可反复执行；
全部断言通过时退出码为 0。真实输出存档：`docs/demo-run.txt`（33 项断言）、
`docs/revocation-demo-run.txt`（56 项断言）、`docs/pytest-run.txt`（24 个用例）。

## 三、在 /docs 上手工演示的路径

打开 <http://localhost:8000/docs>，按下面顺序「Try it out」：

1. `POST /api/admin/reset-demo` → Execute（重置标准剧情）。
2. `GET /api/students/S2026001` → 看到林晓的 8 条外校记录与 1 条已确认抵认 `R3→C31`。
3. `GET /api/catalog` → 查看 6 门必修、14 个认可组合及构件。
4. `POST /api/trials`，body：

   ```json
   {"student_id": "S2026001",
    "tentative": [{"required_course_id": "R2", "combo_id": "C21"}]}
   ```

   响应 `result.comparison` 给出：基线补修 **56** 学时、带暂选 **96** 学时、`delta_makeup_hours: 40`、
   `tentative_causes_more: true`；两份 `makeup_list` 即各自最省补修清单。
5. 复制响应里的 `trial_id`，调 `POST /api/trials/{trial_id}/confirm` → 201（更差但合规，照样确认）。
6. 旧试算冲突剧情：
   - `POST /api/trials` 对 `S2026002` 暂选 `R1→C12`，记下 `trial_id`（旧试算）；
   - `POST /api/confirmations` 对 `S2026002` 提交 `[{"required_course_id":"R2","combo_id":"C21"}]`
     （事后占用 `MATH-EXT-01`）；
   - `GET /api/trials/{旧trial_id}` → `live_check.stale=true, valid=false`，错误码 `RECORD_ALREADY_USED`；
   - `POST /api/trials/{旧trial_id}/confirm` → **409 BATCH_INVALID**，整批退回；
     再 `GET /api/students/S2026002` 可见种子确认 `R3→C31` 与期间确认 `R2→C21` 都在，唯独 `R1` 未写入。
7. 边界：`POST /api/students/S2026001/records` 反复加记录到第 17 条 → `409 RECORD_LIMIT`。
8. **组合撤回与改用释放记录**（Swagger 中展开标签「组合撤回（教务）」，或直接跑
   `python3 scripts/demo_revocation.py`，该脚本会自动完成下面全部铺垫与断言）：
   - 先造「批错组合已用于整届」的局面（脚本已自动做；手工可按下面 curl）：
     ```bash
     # S2026001 同一批确认 [R2→C21, R6→C61]（C21 即批错组合，占用 MATH-EXT-01）
     curl -s -X POST localhost:8000/api/confirmations -H 'Content-Type: application/json' -d '{
       "student_id":"S2026001","selections":[
         {"required_course_id":"R2","combo_id":"C21"},
         {"required_course_id":"R6","combo_id":"C61"}]}'
     # S2026002 也用了 C21
     curl -s -X POST localhost:8000/api/confirmations -H 'Content-Type: application/json' -d '{
       "student_id":"S2026002","selections":[{"required_course_id":"R2","combo_id":"C21"}]}'
     ```
   - `POST /api/combos/C21/revoke`，body `{"reason":"组合认定错误","operator":"教务-王老师"}`
     → 200，响应 `roster` 即撤回时冻结的名单，每条含 `student_id`/`student_name`、
     `required_course_id`/`required_name`、`batch_id`（原确认批次）、`confirmed_at`、
     `released_records`；顶层有 `affected_count`/`student_count`/`released_record_count`。
   - 再次 `POST /api/combos/C21/revoke` → 200 且 `revocation_id` 与名单完全相同
     （`already_revoked: true`）；`GET /api/combos/C21/revocation`、`GET /api/revocations`
     同样查这份名单。
   - 核对排除与拒绝：`GET /api/catalog` 中 R2 的 `combos` 只剩 `C22/C23`，
     C21 出现在顶层 `revoked_combos`；对 C21 发起 `POST /api/confirmations`
     或确认含 C21 的旧试算单 → `409 BATCH_INVALID`，明细错误码 `COMBO_REVOKED`，
     整批不写入；`GET /api/students/S2026001` 可见 `R2→C21` 消失而**同批的 `R6→C61` 仍在**，
     种子 `R3→C31` 也在。
   - 改用释放的记录：`POST /api/trials` 对 S2026001 暂选
     `[{"required_course_id":"R1","combo_id":"C11"},{"required_course_id":"R2","combo_id":"C22"}]`
     → `live_check.valid=true`，方案补修 56 学时，其中 `R1→C11` 占用的正是从 C21 释放的
     `MATH-EXT-01`；`POST /api/trials/{trial_id}/confirm` → 201，
     学生最终确认态 `{R3:C31, R6:C61, R1:C11, R2:C22}`。

## 四、API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查 |
| GET | `/` | 入口与指引 |
| GET | `/docs` | Swagger UI（FastAPI 自动生成） |
| GET | `/api/students` | 学生列表（记录数/确认数） |
| POST | `/api/students` | 新建学生 |
| GET | `/api/students/{id}` | 学生详情：16 条上限、外校记录、已确认抵认及占用记录 |
| POST | `/api/students/{id}/records` | 加外校记录（≤16；代码须在目录；同代码唯一） |
| DELETE | `/api/students/{id}/records/{rid}` | 删未被确认占用的记录 |
| GET | `/api/catalog` | 必修学时 + 每门必修的认可组合（含外校构件学时） |
| POST | `/api/trials` | 发起试算（可带 `tentative` 暂选；空列表=纯自由最优） |
| GET | `/api/trials/{tid}` | 旧试算快照 + 按当前记录的冲突复检（指纹 stale） |
| POST | `/api/trials/{tid}/confirm` | 按当前记录确认该试算暂选，整批事务 |
| POST | `/api/confirmations` | 直接提交一批确认，同样整批核对、事务写入 |
| POST | `/api/combos/{combo_id}/revoke` | **按组合编号撤回**（body 可选 `reason`/`operator`）；幂等，重复撤回返回同一名单 |
| GET | `/api/combos/{combo_id}/revocation` | 查撤回单 + 撤回时冻结的受影响名单（学号/必修课/原确认批次/释放记录） |
| GET | `/api/revocations` | 全部撤回单列表（含受影响学号摘要） |
| POST | `/api/admin/reset-demo` | 清空并重播种子（演示可重复；撤回单与名单一并清空） |

错误体统一为 `{"error": {"code", "message", "details"}}`，常用码：
`STUDENT_NOT_FOUND`、`COMBO_NOT_FOUND`、`COMBO_MISMATCH`、`COMBO_REVOKED`（组合已被教务撤回，
出现在试算预检/确认退回明细中）、`REVOCATION_NOT_FOUND`、`REVOCATION_FAILED`、
`REQUIRED_NOT_FOUND`、`RECORD_MISSING`、`RECORD_ALREADY_USED`、`RECORD_CONFLICT_IN_BATCH`、
`REQUIRED_ALREADY_CONFIRMED`、`DUPLICATE_REQUIRED`、`RECORD_LIMIT`、`RECORD_DUPLICATE`、
`RECORD_IN_USE`、`BATCH_INVALID`、`BATCH_CONFLICT`、`TRIAL_ALREADY_CONFIRMED`。

## 五、数据模型与求解口径

```
students 1—N student_records（每生 ≤16，UNIQUE(student, ext_code)）
required_courses 1—N combos 1—N combo_items N—1 ext_courses
students 1—N recognitions N—1 combos
recognitions 1—N recognition_records N—1 student_records（UNIQUE(record_id) 全局一条记录只用一次）
trials（试算快照，不关联 recognition_records，即不占记录）
combo_revocations 1—1 combos（UNIQUE(combo_id)：一个组合至多一条撤回单，幂等）
combo_revocations 1—N revocation_affected（撤回瞬间冻结的学号/必修课/原批次名单快照）
revocation_affected 1—N revocation_affected_records（当时释放的修课记录明细）
```

- **撤回事务**（`service.revoke_combo`，`BEGIN IMMEDIATE` 单事务）：
  插撤回单 → 把该组合**当前所有已落账 recognitions** 快照进 `revocation_affected`
  （含原 `batch_id` 与释放记录）→ 删 `recognition_records` 链接（释放 `UNIQUE(record_id)` 占用）
  → 删该组合的 `recognitions` → 回填计数。只按 `combo_id` 精确删除，同批次其他组合的
  recognition 与占用不动；任何一步失败整体回滚。
- **幂等名单**：组合已有撤回单时，`POST .../revoke` 直接返回首次冻结的 roster
  （首次撤回后原 recognitions 已删，不能重新快照），重复撤回/查询永远是同一份名单。
- **撤回生效后的排除点**：`catalog` 不把撤回组合放进任何必修的 `combos`（另列 `revoked_combos`）；
  `state_for_planning`/求解选项装载过滤撤回组合；`validate_selections` 对撤回组合报
  `COMBO_REVOKED`；`apply_batch` 在写事务内再做一次守卫（堵住校验与写入之间的交错），
  旧试算确认失败时试算置 `conflict`；指纹含撤回集合，旧试算会被检出 `stale`。
- 组合可行性：组合内每个外校代码都能在该生记录中找到（按 `ext_code` 匹配）。
- 抵认学时 = 组合所匹配记录的当前学时之和，按必修学时封顶；
  某门必修的补修学时 = `max(0, 必修学时 − 抵认学时)`；补修清单 = 补修学时 > 0 的必修项。
  （这是把「学时差」落到可计算口径的建模选择；若学校实际按课程整门认定，
  只需把选项成本改为 0/必修学时，求解器与接口结构不变——见 DELIVERY.md 余项。）
- 精确求解：记录子集位掩码（≤16 → 2^16）+ 按必修顺序的 DP，
  锁定项（已确认 + 老师暂选）先占用记录，其余必修求全局最小补修学时；
  同分时按「占用记录更少 → 组合 id 字典序」确定唯一方案。

## 六、目录结构

```
app/
  main.py          # FastAPI 入口、lifespan 播种、异常处理、/docs
  db.py            # SQLite 连接、PRAGMA、建表 DDL、BEGIN IMMEDIATE 事务助手
  schemas.py       # Pydantic 请求模型（含 RevokeRequest）
  errors.py        # 统一业务错误
  solver.py        # 位掩码 DP 最省补修求解与方案对比
  seed.py          # 演示种子数据与重置（含撤回表清理顺序）
  service.py       # 状态装载、整批校验、试算编排、确认事务、组合撤回与名单
  routers/api.py       # 学生/记录、目录、试算、确认、重置路由
  routers/revocations.py  # 组合撤回 / 撤回名单 / 撤回列表路由
scripts/demo.py            # 基线端到端演示（纯标准库，含断言，33 项）
scripts/demo_revocation.py # 撤回与改用释放记录演示（纯标准库，56 项断言）
tests/test_api.py          # 17 个基线 pytest 用例（TestClient + 临时 SQLite）
tests/test_revocation.py   # 7 个撤回用例（名单/幂等/拒绝/原子回滚/TOCTOU/多线程交错）
docs/              # 实测输出存档（demo-run / revocation-demo-run / pytest-run）
Dockerfile / docker-compose.yml / requirements.txt / pytest.ini
```

测试：`python -m pytest tests/ -v`（当前 **24 passed**）。
