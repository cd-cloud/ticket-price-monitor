# 项目约定（AGENTS.md）

## 架构与目录
- `core/`（配置与 SQLite 仓储）→ `domain/`（纯领域模型与规则）→ `providers/`（各平台实现：携程/飞猪/国航/Priceline）→ `services/`（应用编排、查询、甩尾、设置、档案）→ `web/`（FastAPI 路由）与 `static/`（原生 ES Modules 前端）。
- 前端模块在 `static/app/*.js`，由 `static/app.js` 入口导入，不使用打包器；新增/删除导出函数需同步 `tests/esm_ui_harness.cjs`（使用默认模块列表自动加载）。
- 本机运行数据（`runtime/`、`config.json`、`.env`、`output/`、`vendor/flyclaw/config.local.yaml`）禁止提交 Git；测试一律用临时目录与 mock，不读取真实 `.env` 或 `runtime/`。

## 构建与测试命令
- Python：`python -m compileall -q .` 与 `python -m pytest -q -o faulthandler_timeout=60`。
- 前端：`node --check static/app/*.js` 与 `node --test tests/test_app_infrastructure.cjs tests/test_tail_ui.cjs`。
- 本地工具链（若存在 `../.tools/`）：Python 用 `../.tools/venv/bin/python`，Node 用 `../.tools/node24/bin/node`；Playwright 真实 Chrome smoke 用 `channel="chrome"`：
  - `python main.py local-smoke-test`
  - `python tests/browser_airchina_smoke.py --output-dir /tmp/ac-smoke`
  - `python tests/browser_tail_smoke.py --output-dir /tmp/tail-smoke`
  - `python tests/browser_ui_stress.py --output-dir /tmp/stress-smoke`
- CI：GitHub Actions `.github/workflows/tests.yml`（Python regression / Frontend regression / Offline browser smoke），向 `main` 提 PR 必须通过。

## 业务红线与 Invariants
- **测试日期不得写死近期日期**：航班日期测试一律使用 `2099-01-01` 等远期日期或 `date.today() + timedelta(days=…)` 动态未来日期（曾因写死日期过期导致 CI 失败）。
- **甩尾不查直飞比价**：甩尾仅查询 A→C 联程（只坐 A→B），不发起 A→B 直飞基准或同首段补查请求，不展示直飞差价（`max_baseline_queries` 固定为 0）。
- **甩尾查询表单精简**：「舱位与航司」只展示人数、舱位、航司单一下拉；查询前价格上限、起飞时段窗、自定义航司覆盖框、`filter_scope` 选择不进入界面，请求构造固定 `max_price=null`、无时段限制、`filter_scope="first_leg"`，航司以 `tailAirlineSelect` 为准（价格过滤统一走结果区列表筛选）。
- **甩尾报价正确性**：不同币种、计价口径（每人/总价）、人数、尾段城市或不完整航段不得合并为同一报价；平台价格分别独立展示；携程与飞猪不做跨平台“全网最低价”合并；空结果/未完成不等于无航线。
- **复核子任务不抢占主任务**：`mode="recheck"` 任务不进入 `/api/tail-discovery/jobs`、`/api/tail-discovery/jobs/latest` 或任务下拉（仍可按 `job_id` 查询状态与结果）。复核成功时同事务把引用旧报价 ID 的检查点 `result_ids` 重定向到新行，旧行保留 `recheck_outcome` 审计并标过期；前端原地复核不修改全局 `submitting`/`activeId`/`selectedId`。
- **冷却跳过按平台隔离且幂等**：`skip-cooldown` 只作用于目标冷却平台子任务，不影响其他并发冷却平台；任务未在冷却或已结束时返回 `skip_ignored` 且不写入跳过标志。运行中「跳过等待」按钮必须保持可点击（不被 `tailBusy()` 禁用）。
- **任务轮询单链**：`pollTailDiscoveryJob` 使用 `pollSeq` 代次号使被取代的旧 tick 失效（含 `await` 之后），不得让旧快照覆盖完成状态或衍生多条轮询链。
- **平台启用开关**：`config.json` 中 `providers.<name>.enabled=false` 的平台不出现在航线表单，不触发登录提示横幅，也不计入浏览器档案「待登录」角标。
- **全局禁用态样式**：`button:disabled` 必须有明显置灰与 `cursor: not-allowed`，不能看起来像可点击按钮。
- **凭据与密钥**：平台密码与飞猪 API Key 只能加密存于 `credentials.enc.json`（Fernet + 本机主密钥），接口仅返回脱敏摘要，不写日志。
- **界面文案**：本机自用工具，不堆砌说教式风险提示；保留必要的价格口径（含税/不含税、总价未核实）与操作状态说明。

## 发布检查
- 合并到 `main` 前本地全量 pytest、Node 测试、离线浏览器 smoke 全绿，并在 GitHub PR 上等待 CI 通过后合并。
- 涉及行为变更时同步更新 `README.md` 与 `docs/` 下对应文档，避免文档描述旧行为。
