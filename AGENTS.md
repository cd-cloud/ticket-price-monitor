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
- **平台启用开关**：`config.json` 中 `providers.<name>.enabled=false` 的平台不出现在新建航线的平台勾选框、不触发登录提示横幅（含 `awaitingProvider` 等待态），也不计入浏览器档案「待登录」角标。编辑本就已勾选该停用平台的存量航线时，以「（已停用）保留中」的可取消勾选胶囊保留原配置（取消勾选保存即移除；后端同样只允许保留原已含停用平台，拒绝新增停用平台）；档案页仍展示停用卡片（`login_state="disabled"`、按钮禁用），航线卡注明已停用平台暂不查询，任务页摘要说明因平台停用未列出的航线数。开启窗口接口失败（如 409）时必须清除 `awaitingProvider` 并停止锁轮询，不得残留虚假「窗口已打开」横幅。
- **机场解析与键盘不偷换**：同码城市/机场条目按精确展示标签与别名解析（选择双流或 `双流 (CTU)` 不得变城市全部，`成都xyz (CTU)` 等未知括号前缀返回空并提示，输入 `上海 虹桥` 等带空格词可命中联想）；非法字符串不得大写透传为代码（非 3 位字母数字代码返回空并提示；未收录的合法 3 位字母码允许按码查询，但失焦 meta 明示「未收录三字码」）。机场联想支持 ArrowUp/Down 高亮（已选完整标签按 ArrowDown 也能重开对应项）、Enter 选中且不提交表单、Escape 关闭，选项 `tabIndex=-1` 不抢 Tab 焦点；选中后 400ms 内重新输入立即清除联想锁并出新建议。
- **下周五与候选来源一致**：快捷「下周五」恒指下一个自然周的周五（周一 +11 … 周五 +7、周六 +6、周日 +5），不与明天/后天重叠、快捷按钮 `aria-pressed` 互斥。航司推荐匹配 2 位航司码（不能走 3 位机场码清洗函数），无专属名单航司回退 `DEFAULT`；回填条件时若勾选集等于该来源推荐集（扣端点）则恢复 `candidatesManual=false`（来源下拉与摘要一致），自定义子集/手动勾选才标「自定义勾选」（`updateTailCandidateSummary` 同步把 `tailCandidateProfileSelect` 显示值设为 `CUSTOM` hidden 选项，不得下拉显示推荐而摘要写自定义）。后端入库 `job.payload.candidates` 必须是规范化后的有效候选集（与执行一致，不静默丢城造成快照 4 城执行 3 城）；条件快照优先展示 `effective_candidates`。
- **任务取消/部分完成/历史展示**：非运行任务（含双平台子卡）的 `pending` 城市显示「未查询（已停止）」，不显示原始英文枚举或裸 phase 码（`cancelled_before_query` 等 phase 标签需中文化或隐藏），`stop_reason` 文案后端与前端双重中文化；有失败城市的 `finished` 任务徽标与历史子行标「部分完成」（warning 色，非绿色全成）。历史子行用当次运行的 `result.saved`/`newly_saved` 与秒级提交时间区分（检查点根累计值 `checkpoint_saved` 用于组/当前进度，不涂到每次子行上冒充当次成果）。切换到不同任务时清空旧任务的日期/平台/价格等结果筛选；平台筛选非空时即使结果只剩单平台也保留快捷胶囊可见可清除。定时保存成功清除旧红错，频率 7 天显示「每周」。
- **重试失败合并回原检查点**：单平台 `retry-failed` 复用 `resume` 检查点语义，只重查未完成/失败城市并共享原检查点根，结果合并展示、已存计数取检查点实际条数，不新建只含失败城市的割裂视图。
- **全局禁用态样式**：`button:disabled`（含 `.primary:disabled`、`.ghost:disabled`、`.provider-pill.is-disabled`）必须有明显中性灰底、可读文字对比度（≥4.5:1）与 `cursor: not-allowed`，不得只降整体 `opacity` 让绿底白字变成浅绿或让原因小字看不清。
- **焦点与吸顶避让**：可聚焦元素与标题设 `scroll-margin-top` 避开吸顶导航/甩尾工具条；桌面非甩顶 tab 吸顶栏用不透明背景与遮挡裙边防止缝隙漏半截文字；≤960px 导航 `static` 时甩尾结果工具条也 `position: static`（不悬空吸在回退 `top` 造成透明带漏字）；手风琴容器内 summary 焦点框用 `outline-offset: -3px` 内缩防裁切。Toast 由 `positionCompletionToast` 动态定位在当前可见导航栏（以及已吸住的甩尾工具条）下方 8px 水平居中（内联 `!important` 覆盖样式表 top，并监听滚动/缩放同步），无论在页面顶部还是吸顶态都不遮挡导航；宽度上限用 `100%` 而非 `100vw` 防滚动条偏移，支持点击与 `Escape` 关闭并清除定时器。
- **改期前参考价不计信号**：`date_snapshot_mismatch` 的旧日期快照仅作「改期前参考」（状态「待查新日期」），`target_price_hit=false`、涨跌额方向为 `None`，不进「当前最低 / 较上次降价 / 目标价达标」指标、分组 `best`/`priced` 或行绿底高亮（含分组明细行）。
- **国航提交与校验错误解锁**：`mutate` 的 4xx 视为明确拒绝（`uncertain=false`），必须在 `busy=false` 后重绘 `renderSessionControls()`（必要时先 `refresh()` 同步 `queryRunning` 再恢复具体错误文案），不得让提交按钮静默锁死只能点刷新记录；FastAPI 422 数组 `detail` 格式化字段错误文案，非 4xx 才提示点「刷新记录」。`#airchinaExperimentError` 位于表单提交按钮上方，报错时滚动入视野；会话 `closed` 时步骤条回第 1 步而非沿用历史完成任务画 `[D,D,D,A]`，`preparing` 时 `nextAction` 显示正在准备。
- **测试必须实际被 pytest 收集**：测试方法必须定义在 `TestCase` 类体内或模块顶层（不得缩进在 `if __name__ == "__main__": unittest.main()` 之后变成永不执行的死代码）。
- **凭据与密钥**：平台密码与飞猪 API Key 只能加密存于 `credentials.enc.json`（Fernet + 本机主密钥），接口仅返回脱敏摘要，不写日志。
- **界面文案**：本机自用工具，不堆砌说教式风险提示；保留必要的价格口径（含税/不含税、总价未核实）与操作状态说明。

## 发布检查
- 合并到 `main` 前本地全量 pytest、Node 测试、离线浏览器 smoke 全绿，并在 GitHub PR 上等待 CI 通过后合并。
- 涉及行为变更时同步更新 `README.md` 与 `docs/` 下对应文档，避免文档描述旧行为。
