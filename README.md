# Flight Price Tracker

这是一个只在本地运行的个人航班价格监控工具，基于 Python、Playwright、FastAPI 和 SQLite。它用于查询自己可访问的航班价格，保存历史记录，并在本地 Web UI 中管理航线、查看最新结果和导出报告。

## 当前能力

- 国航支持正式单程监控与独立的「国航官网」工作台：在「设置 → 平台启用」开启国航后，
  可在「航线配置」勾选国航保存正式报价（明确标注每成人不含税口径，不参与跨平台含税比价）；
  「国航官网」页用于首次登录验证、指定航班产品查看与排障，提供进度、人工继续、
  取消和历史记录。复用公共浏览器与查询互斥，不进入甩尾查询。
  网页支持授权后自动确认查询通知，先保存内容再点击；验证码、登录、个人声明、
  预订/支付及未知弹窗不自动操作。默认使用官网表单、等待人工和常驻会话，
  可先准备登录态，再在应用运行期间跨任务复用同一项目 Chrome、上下文和页面。
  空结果或解析不确定不再直接销毁安全会话；验证未解除、取消、超时或访问受限仍清理。
  重启后使用固定持久档案，也可显式恢复仅本机加密的登录态备份；不导出明文 Cookie/token，
  不用于跳过验证码。是否减少真实验证码仍需人工对照验证，不代表已解决无人值守查价。
  与携程查询机制的对照及限制见 [国航实验架构](docs/AIRCHINA_EXPERIMENT.md)。
  新增[国航查询保护](docs/AIRCHINA_QUERY_POLICY.md)：共享运行目录串行准入、重复任务合并、
  120 秒参考缓存、30 秒启动间隔和遇验证/限流后的持久暂停；人工确认才恢复，
  不保证免验证码。缓存明确标注原采集时间，不作为实时票价。
  可选[浏览器环境模拟与网络切换](docs/AIRCHINA_BROWSER_ENVIRONMENT.md)：显式配置视口、
  语言、时区及代理，隔离档案与备份；代理默认不覆盖，不自动轮换或解除暂停。
  提供两个固定桌面预设和 `airchina-environment-audit` 本地一致性检测：
  用临时 Chrome 对比配置/实际值并生成 HTML 报告，不查询官网，不代表免验证码。
  国航默认启用固定 CPU 8 核 / 设备内存 8 GiB 暴露值（`fingerprint.mode=fixed-v1`）；
  WebGL 标识覆盖仍需显式配置，不默认伪造 GPU。可用 `browser_environment: null`
  完全关闭；只覆盖新文档 Window/iframe，Worker 等指纹面不变，不保证绕过验证。

- 已完整迁移 [FlyClaw](https://github.com/AI4MSE/FlyClaw) 固定提交的 CLI、数据源、配置和缓存，
  并保留 Apache-2.0 许可证。`flyclaw_cli.py` 可直接执行；国航作为独立 Source 复用同一
  `query_by_route` 和标准航段模型，也可在「国航实验」选择 `query_engine=flyclaw`。
  国航没有官方 API 授权时仍走官网浏览器通道及人工验证，输出仅为不含税参考起价。
  国航 Source 已支持城市多机场串行展开、四舱位、全局结果限制和总超时诊断；
  往返/中转完整航段尚未完成采集，不会静默降级或拼造价格。
  FlyClaw 密钥应放在已忽略的 `vendor/flyclaw/config.local.yaml` 或由 `FLYCLAW_CONFIG_FILE` 指定的本机文件，不要修改并提交跟踪的 `config.yaml`。
  与 `fliggy_mcp.py` 的逐项能力差异见 [迁移清单](docs/AIRCHINA_FLYCLAW_PARITY.md)。

- 本地 Web UI 管理单程、往返、多程、多城市组合航线。
- 支持携程查询，城市输入支持中文城市名、机场名和三字码。
- 支持舱位、直飞/中转、人数和航司偏好筛选。
- 支持手动查询单条航线、整组航线或全部航线。
- 支持每条航线开启 12 小时自动查询，不同航线之间至少间隔 10 分钟。
- 查询结果写入本地 SQLite，并生成 CSV 和 Markdown 报告。
- 凭证、`.env`、浏览器 profile 和登录状态只保存在本机；POSIX 下运行目录尽量为 `0700`、敏感文件为 `0600`，既有状态文件和 FlyClaw local config 加载时也会迁移权限。
- 报价入库前统一核对实际机场、日期、舱位、中转和 provider 能力；无法确认的实验报价会失败关闭。
- 完整网络响应正文不写入 SQLite；CLI/甩尾/浏览器路径的持久化 URL 仅保留白名单业务 query（如出发日期 `ddate`）并去除 fragment、token 等敏感参数及 token-like path，日志、`/api/log`、dashboard、内存 job、queue、attempt 和 CSV 会脱敏；普通查询/甩尾诊断的完整页面截图/HTML、trace 只有显式设置 `FLIGHT_TRACKER_CAPTURE_DEBUG_PAGES=true` 才保存（显式 inspect/probe 命令另有各自开关）。
- 路线组的原始机场、provider、航司和 segment 集合在规范化前限制规模；配置写入使用跨进程锁，检测到其他进程已更新时返回冲突而不是覆盖。
- 甩尾查询先过滤再选优，按完整购票行程平铺展示方案卡（买到尾段城市、只坐航段、出发日期徽标、乘坐/不坐航段与各平台独立报价）；单条「重新查此行程」原地复核并原位更新价格，不切换当前任务。
- 甩尾可一次并行查询携程和飞猪，分别展示平台状态，并统一查看、按平台筛选结果。
- 支持断点继续、刷新已发现报价、单行程复核与城市/时间/结果数预算。
- 支持把当前甩尾条件保存为每天、每 2 天或每周定时查询；服务运行时自动执行，日期过期自动停用。
- 甩尾仅查询 A→C 联程（只坐 A→B），不查询直飞基准或计算直飞差价；结果按完整购票行程平铺展示各平台独立报价、采集时效与含税/人数口径。
- 「设置」页可开关各查询平台、配置飞猪 FlyAI API Key（主密钥加密存储）、降价通知（Bark/Webhook/macOS）与 macOS 开机自启。临时停用平台时，已含该平台的存量航线编辑默认保留该勾选（标「已停用 / 保留中」，取消勾选才移除），航线卡与任务摘要明示停用影响。
- 「航线配置」与「查询任务」对出发日期已过的航线提供「已过期」筛选与一键顺延至未来指定天数出发；航线改期后旧日期快照标为「待查新日期 / 改期前参考」，不计入当前最低价、目标价达标或降价统计。

甩尾执行模式、数据迁移和测试说明见 [docs/TAIL_DISCOVERY.md](docs/TAIL_DISCOVERY.md)。
新版甩尾工作区、任务结果隔离、断线恢复与 UI 测试见 [docs/TAIL_UI_WORKSPACE.md](docs/TAIL_UI_WORKSPACE.md)。
双平台查询的检索方式、独立预算、失败恢复与接口见 [docs/TAIL_MULTI_PROVIDER.md](docs/TAIL_MULTI_PROVIDER.md)。
国航正式报价口径与历史分阶段验收说明见 [docs/AIRCHINA_INTEGRATION.md](docs/AIRCHINA_INTEGRATION.md)。

## 常用命令

```sh
python -m pip install -r requirements.txt -c requirements-constraints.txt
python -m playwright install chromium
python main.py init-config
python main.py serve-ui --host 127.0.0.1 --port 8765
```

打开：

```text
http://127.0.0.1:8765
```

手动运行查询：

```sh
python main.py run-once --provider ctrip
```

生成报告：

```sh
python main.py report
```

导出 CSV：

```sh
python main.py export-csv
```

## 浏览器后端策略

默认使用本机 Chrome，并使用持久化 profile 保存站点状态。备用后端是 Playwright Chromium。配置项在 `config.json` 的 `defaults.browser_backend` 和 `defaults.browser_backend_fallbacks`；如果默认后端是 Chrome 但没有显式配置 fallback，程序会自动补 `playwright` 作为备用。

`rebrowser`、`patchright` 和 `camoufox` 属于实验性 anti-detect backend，**默认关闭**。只有显式设置 `FLIGHT_TRACKER_ENABLE_ANTI_DETECT_BACKENDS=1` 后，它们才会出现在 CLI 可选列表并允许配置；关闭时配置或实例化会直接报错，不会静默切换。它们不提供验证码破解，也不应被当作绕过 403/429/432 或人工验证的手段。

携程流程会优先用 Chrome persistent profile 直接打开结果页。Ctrip 不再强制先走账号密码登录，因为实际查询页可以在未预登录状态下完成；如果站点需要人工处理登录或验证，可以先通过 session bootstrap/手动浏览器 profile 让状态保留下来。

诊断接口：

```text
GET /api/browser-session/diagnostics
```

它会返回当前默认 backend、每个 provider 的 backend 顺序、Chrome profile 路径和是否需要登录提示。

## 本地 UI 安全

默认绑定 `127.0.0.1` 时不要求 token，但所有浏览器变更请求都必须来自完全相同的 scheme、host 和 port；其他 localhost 端口不再被视为同源。若设置了 `FLIGHT_TRACKER_UI_TOKEN`，根页面先显示登录表单，token 通过同源 POST 换成 HttpOnly、SameSite=Strict cookie，不写入 URL 或 Web Storage。

不允许直接以明文 HTTP 绑定非本机地址。远程管理需同时满足：

- `FLIGHT_TRACKER_UI_TOKEN` 至少 24 个字符；
- 已在可信反向代理终止 TLS；
- 设置 `FLIGHT_TRACKER_UI_BEHIND_HTTPS_PROXY=1`。

## 查询可信度

每条结果的 `raw_payload` 会记录解析来源：

- `parser`: 例如 `ctrip_single_network`、`ctrip_single_visible`、`ctrip_multi_city_network`。
- `parser_confidence`: `high`、`medium` 或 `low`。
- `detail_quality`: `complete`、`partial` 或 `price_only`。
- `detail_source`: 例如 `network_exact`、`network_low_price_calendar`、`visible_row`。

携程普通查询（单程、往返、多程）现在只保存符合实际航线、日期、舱位和航司条件的结构化行程报价。
价格与航班详情绑定为同一个快照，页面后续响应不会替换已选报价的航班。
低价日历和纯页面文字不再兜底为已确认报价；缺少证据时会报告无法确认，而不是按查询条件补全事实。
旧数据中的 `visible_row`、`network_low_price_calendar` 等来源标签仍保留，不自动升级。
查询批次隔离与迁移说明见 [docs/CTRIP_QUERY_INTEGRITY.md](docs/CTRIP_QUERY_INTEGRITY.md)。

## 目录结构

```text
main.py                    # CLI 入口
core/                      # 配置、SQLite 存储、私密文件权限与报告分析
services/                  # 应用编排、查询、航线 CRUD、报告与档案服务
browser/                   # 浏览器自动化协调、环境/指纹与会话治理
backends/                  # 浏览器后端（Chrome/Playwright/可选反检测）
providers/                 # 各平台查询与解析（携程/飞猪/Priceline/国航）
tail/                      # 甩尾发现模型、批次任务、历史与定时
experiments/               # 国航隔离实验工作台与访问保护
scheduling/                # 后台 12h 错峰轮询与定时调度
web/                       # FastAPI 路由与控制台数据组装
tools/                     # 本地/内部 smoke 与工具脚本
static/                    # Web UI JS/CSS
templates/                 # Web UI 模板
runtime/                   # 本地运行数据，不应提交
output/                    # 导出报告，不应提交
```

## 自动测试

每次推送、创建或更新 PR 都会运行 GitHub Actions 的 `Automated tests`：

- `Python regression`：Python 3.12 全量回归，并保存 7 天的 JUnit 测试报告。
- `Frontend regression`：Node.js 24 的 JavaScript 语法检查和前端回归。
- `Offline browser smoke`：Playwright Chromium 全请求拦截的国航 UI 与高数据量压力检查，不访问航班平台。

不需要配置飞猪 API key 或其他平台账号，也不安装 FlyAI CLI。Python 直接依赖由 `requirements-constraints.txt` 固定到已回归版本。
测试使用模拟平台响应；Python 测试只允许连接本机回环地址。
在仓库 **Actions → Automated tests** 查看结果，或通过 **Run workflow** 手动重跑。
详细范围和本地复现命令见 [docs/TESTING.md](docs/TESTING.md)。

## 注意事项

- 只查询自己的账号和个人使用场景。
- 避免高频刷新网站页面。
- 网站页面结构可能变化；查询失败时优先看 `runtime/flight_tracker.log`、`runtime/tail_diagnostics/` 和 `runtime/tail_traces/`。
