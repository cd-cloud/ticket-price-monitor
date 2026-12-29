# 自动回归测试

## 触发和查看结果

工作流 `.github/workflows/tests.yml` 在所有分支推送、PR 创建/更新及手动触发时运行。
进入 GitHub 仓库的 **Actions → Automated tests**，查看三个检查：

1. **Python regression**：现有 Python 测试，包括查询锁、自动调度、报价校验、
   历史排序、预算及任务恢复；另覆盖诊断 capture opt-in、敏感文件权限、日志/URL 脱敏、
   原始输入上限和跨进程配置冲突；也覆盖 Priceline 卡片方向/舱位绑定、dashboard 派生字段、内存 job/queue、旧库迁移和默认关闭的实验 backend 开关。
2. **Frontend regression**：前端语法和 Node 原生测试，包括展示、筛选、提交参数及
   航线组在不同币种/人数/舱位下禁止直接比价。
3. **Offline browser smoke**：Playwright Chromium 全请求拦截的国航 UI 与高数据量压力检查。

同一分支或 PR 的新运行会取消旧的未完成运行。任务有超时限制。
Python 测试报告只上传 `test-results/python.xml`，保留 7 天；
前端结果在步骤日志中查看。不会上传本地配置、数据库、浏览器 profile 或运行目录。

失败时展开红色步骤查看具体测试和报错。修复并推送后会重新测试。
这只是自动检查，不会自动修复、部署或修改代码。
是否将检查设为合并前必需，需要另外配置 GitHub 分支保护，本次不修改仓库设置。

## 无需平台密钥

- 工作流不引用任何仓库 Secret，不需要飞猪 API key、携程账号或登录态。
- 不安装 FlyAI CLI，不执行真实平台查询脚本；浏览器 job 只安装 Playwright Chromium，页面请求全部在本机拦截。
- Python 使用 `pytest-socket` 只允许 `127.0.0.1`、`::1` 和 Unix socket，
  供本地冒烟服务、异步运行时使用；意外的外部 Python socket 连接会使测试失败。
- 这不是操作系统网络沙箱，不能限制独立子进程。当前平台调用在测试中被模拟，
  新测试也必须保持该约束，不能加入真实 CLI 或浏览器查询。
- 安装依赖和 GitHub Actions 上传报告仍需要网络；“离线”指测试不查询航班平台。

## 本地复现

在项目目录中，使用 Python 3.12 和 Node.js 24：

```sh
python -m pip install -r requirements-dev.txt -c requirements-constraints.txt
python -m pytest tests -q -ra --allow-hosts=127.0.0.1,::1 --allow-unix-socket --junitxml=test-results/python.xml
for file in static/app.js static/app/*.js static/airchina_experiment.js; do node --check "$file"; done
node --test tests/test_tail_ui.cjs tests/test_app_infrastructure.cjs tests/test_airchina_ui.cjs tests/test_airchina_frontend_parity.cjs tests/test_airchina_dashboard_r2.cjs tests/test_airchina_form_parity.cjs tests/test_ui_rules_workspace.cjs tests/test_ui_rules_common_profiles.cjs tests/test_ui_rules_settings.cjs tests/test_ui_rules_forms.cjs
```

测试报告目录已加入 Git 忽略规则。上述 Python/Node 回归无需浏览器；可选的 patchright、rebrowser-playwright 未安装时会跳过。复现 CI 的离线浏览器 job：

```sh
python -m playwright install chromium
FLIGHT_TRACKER_TEST_BROWSER_CHANNEL= python tests/browser_airchina_smoke.py --output-dir /tmp/airchina-smoke
FLIGHT_TRACKER_TEST_BROWSER_CHANNEL= python tests/browser_airchina_formal_smoke.py --output-dir /tmp/airchina-formal-smoke
FLIGHT_TRACKER_TEST_BROWSER_CHANNEL= python tests/browser_ui_stress.py --output-dir /tmp/ui-stress
FLIGHT_TRACKER_TEST_BROWSER_CHANNEL= python tests/browser_ui_ten_rules.py --output-dir /tmp/ui-ten-rules
```

`tests/browser_ui_ten_rules.py` 在隔离临时配置 + `TestClient` + Playwright 路由拦截下运行（不绑定端口、所有写请求仅本地桩接住），用真实浏览器逐项验收 10 条 UI 准则：无彩色左竖条、正常状态去胶囊且异常徽标醒目（同时保留达标绿行/绿胶囊与不含税琥珀参考胶囊）、无字段复述副文案与重复确认弹窗文案、任意时刻可见模态 ≤1（MutationObserver 峰值监测）、未配置凭据单动作行整行点击与键盘可达/多动作行不误加整行点击、0 计数未激活筛选标签隐藏、单操作确认放弃草稿与 dirty 拦截测试通知、表单与提交按钮顺序、抽屉历史与懒加载骨架固定容器零位移、日志框固定高度、禁用按钮中性灰底与 ≥4.5 对比度以及 390/320px 达标行浅绿底与零横向溢出。

## 甩尾折叠组件样式构建

只有修改 `tools/tail-accordion.scss` 或 Bootstrap 版本时需要重新构建：

```sh
npm ci
npm run build:tail-ui
```

- `bootstrap@5.3.8` 与 `sass@1.107.1` 固定于 `package.json` 和 `package-lock.json`，
  只用于构建；`node_modules/` 已加入 Git 忽略规则。
- 产物 `static/vendor/tail-accordion.css` 随代码交付，运行时只读取本地静态文件，
  不访问 CDN，不需要 npm 或 Bootstrap JS。MIT 文本位于 `static/vendor/LICENSE-bootstrap.txt`。
- 连续两次构建应产生相同内容。既有 Python/Node 测试不需要安装这些构建依赖，
  但修改源样式后应先重新构建，再运行浏览器冒烟。
- `tests/browser_tail_smoke.py` 同时展开多个设置区，验证 1280、390、320px 的
  通栏布局、字段分栏、箭头样式、无横向溢出，以及手机操作栏不遮挡输入项。
- 可选高数据量检查使用 100 条任务、240 条报价及 20 个历史任务，覆盖快速筛选、
  分页、轮询中刷新、慢响应视图切换、详情抽屉键盘导航和 1280/768/390/320px 布局，
  仍不访问真实平台：

  ```sh
  python tests/browser_ui_stress.py --output-dir ./runtime/ui-stress
  ```

## 本轮范围与限制

- CI 使用 Ubuntu 24.04、Python 3.12、Node.js 24；不是全操作系统兼容性认证。
- Python 直接运行/测试依赖由 `requirements-constraints.txt` 固定；传递依赖仍由包管理器按兼容约束解析。
- CI 的离线浏览器检查使用 Playwright Chromium；系统 Chrome 的其他视觉 smoke 仍可手动运行。
- 测试通过意味着已覆盖规则未回归，不证明真实平台可用、库存完整或排序收益提高。
- 新工作流推送后才会在 GitHub 运行；本地通过不能代替首次远程运行结果。
