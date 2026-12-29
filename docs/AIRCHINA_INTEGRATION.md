# 国航分阶段接入

## 当前进度：单程直飞「每成人不含税起价」已接入正式航线监控；含税结算总价/往返/联程仍未适配

截至 2026-12-26：`airchina` 已注册正式 handler（`has_handler=True`，配置默认禁用，需在「设置 → 平台启用」开启），
支持在「航线配置」作为普通监控航线与携程等平台并列保存，写入正式 `price_snapshots` 并进入详情抽屉、
历史走势、CSV 与 Markdown 报告。当前正式监控的边界如下：

- 仅支持单程直飞（`transfer_policy` 为 `any`/`direct_only`，只取直连行）、1 成人、明确机场三字码
  （如 `PEK`/`SHA`，拒绝 `BJS` 等城市聚合码）、未来 365 天内日期；舱等映射支持
  `economy`/`premium_economy`/`business`/`first`/`economy_plus`/`business_first`，
  `preferred_airlines` 按营销航司码在解析与 outcome 转换双重过滤。
- 落库价格为官网列表页「每成人不含税起价」（`tax_included=False`、`price_kind=starting_fare`、
  `price_basis=per_person`、`priced_passengers=1`，机建燃油另计），**不是含税结算总价，也未确认库存与可出票性**。
  航段 `departure_airport`/`arrival_airport` 规范为三字码（如 `PEK`/`SHA`），页面航站楼标签（`PEK T3`）仅作展示标签。
- 正式监控强制实时查询（`reference_cache=False`，拒绝任何 `query_policy.source=="cache"` 报告写入快照），
  多航线复用常驻会话同一标签页走官网表单；遇安全验证/登录/乘机提示/限流时按 `error_kind`/`recovery_mode`
  区分并在任务行与全局恢复横幅引导人工处理，验证通过后用 `entry_mode="current"` 原地续读写入正式快照，
  不清除其他平台已完成结果或未重查航线的错误。
- 目标价、涨跌与通知严格按口径隔离：含税报价才计 `target_price_hit` 绿达标；不含税起价低于目标价仅作
  「参考低于目标」琥珀提示与「机票价格参考提醒」推送（正文注明不含税与机建燃油另计）。`same_quote_scope`
  对含税标志、`price_basis`、`price_kind` 严格一致才计算涨跌额与降价通知；目标价达标/参考提醒还要求报价与目标币种一致，
  通知金额按币种显示 ¥/$；历史折线/统计只纳入同口径同出发日点，CSV 附带平铺口径列，Markdown 报告按原始出发日分组。
  详见 [查询保护说明](AIRCHINA_QUERY_POLICY.md) 与 [实验架构](AIRCHINA_EXPERIMENT.md)。
- **仍未完成、绝不伪造**：往返/联程价（绝不两单程相加）、中转筛选（`transfer_only` 拒绝）、多人（>1）报价、
  含税结算总价与税费明细（缺少真实结算页样本）。这些条件在表单层直接提示并不允许保存进国航勾选；
  国航也不参与甩尾查询。

2026-10-30 更新：已按携程分层拆出编排、页面状态、稳定等待、解析与结果模块，
并接通独立网页实验任务。详见 [实验任务架构及携程对照](AIRCHINA_EXPERIMENT.md)。
**下文的“不写价格数据库 / 只输出诊断预览”仅指 `airchina-probe` CLI 与「国航官网」实验任务**
（实验任务写专用 `experimental_query_jobs` 表，不写正式 `price_snapshots`）；主面板正式航线监控按上述口径写正式快照。
网页现已支持授权后的查询通知自动确认并保存提示正文，包含最后一条“我知道了”；
本页早期采样及 CLI 的人工提示限制仍有效，自动处理范围以实验架构文档为准。

2026-10-30 使用正常官网表单人工选择 PEK → SHA、2026-11-10、1 成人，
得到新版入口：

```text
https://www.airchina.com.cn/flight/oneway/pek-sha/2026-11-10
```

页面可见出发/到达机场、日期、1 成人和「选择航班」，随后出现「安全验证」
及「请点击上图中的」。用户手动完成验证后，已读取 16 个航班卡片：
经济舱 16 个、公务舱 16 个、超级经济舱 9 个、头等舱 2 个可见起价，共 43 项。
例如 CA1549，PEK T3 → SHA T2，16:30–18:45，经济舱 ¥600 起。
这只是该次采样的公开参考价，不代表当前库存或可出票价格。

官网明确标注「以下价格为每位成人旅客不含税票价」。
`providers/airchina_dom.js` 只读可见 DOM；`providers/airchina_parser.py`
同时校验 URL 和可见机场、日期、人数、行程类型、舱位列标题。
每个起价与同一航班行的航班号/时间/机场/舱位绑定，不读取日历或跨行补全。
当前只接受观察到的同日、单航班行结构；跨日、转机、共享多航班号、
缺失/冲突字段均不作猜测；航司筛选仅指营销航司，实际承运航司仍未知。

解析器原始字段使用 `reference_fare`，明确 `tax_included=false`、`price_kind=starting_fare`、`total_price=null`，
列表参考价的库存/票价产品/可出票性均未确认。诊断 CLI 与实验任务只输出诊断预览/实验记录；
正式监控由 `outcome_from_inspection_report` 将其映射为正式 `ProviderQueryOutcome`（`price=reference_fare`
并附带上述 `quote_terms` 与 `starting_fare` 口径标记后写入正式快照），绝不改写为含税总价。
用户随后手动关闭乘机提示，已展开 CA1549 经济舱和公务舱：

| 舱等 | 产品/子舱位 | 每成人不含税基础票价 | 页面行李摘要 |
|---|---|---|---|
| 经济舱 | 超值特价 K | 600 | 20KG |
| 经济舱 | 特惠折扣 S | 930 | 20KG |
| 经济舱 | 优选折扣 V | 1300 | 20KG |
| 经济舱 | 基础折扣 U | 1830 | 20KG |
| 经济舱 | 经济全价 Y | 2150 | 20KG |
| 公务舱 | 公务折扣 R | 2880 | 30KG |
| 公务舱 | 公务 J | 8390 | 30KG |

这些是采样时的显示信息，不是价格承诺。具体产品使用 `base_fare`、
`price_kind=product_base_fare`，并标记 `fare_product_confirmed=true`；
`tax_included=false`、`total_price=null` 和 `bookable_confirmed=false` 不变。
网页显示的「预估优惠」单独记录，不扣减基础票价；
退改费仅保留原始「5%起」/「0%起」摘要，不推断完整票规。

重要：经济舱产品 DOM 有透明的 `cabinDetails_seatPlaceholder`「剩余0张」，
AX 与 innerText 都能读到，但不应被当成可见余座。采集器显式排除此占位；
这时余座为未知，而不是零。公务舱 R/J 真正可见的余座分别是 3/7，
仅记为 `displayed_seats`，仍不承诺最终库存。

新 `providers/airchina_products.py` 对同一航班行的展开舱等、产品名、
子舱位、基础票价做绑定；过渡加载、验证/提示遮挡、日期不一致、
跨行/跨舱等污染、冲突产品与未知子舱位组合均保守拒绝。
目前只校准以上两类舱等及已观察的子舱位组合，未验证其他组合。
暂无往返、联程、税费/结算总价样本。
未自动处理挑战/确认提示，未进入预订或支付流程。
首页日历曾显示价格，但**日历价不是指定航班报价**。这些观察仅证明该次会话
到达了查询页，不证明无会话直达、其他航线、往返或无人值守运行可用。

此前把“航班动态查询”作为机票联程能力依据是不充分的：动态和订票是不同功能。
后续以真实订票结果页为依据，不根据动态页推断是否支持中转/联程。

### 已实现

- 完整迁移 FlyClaw 固定提交的 CLI、数据源、配置和缓存，保留 Apache-2.0 许可证；
  国航作为独立 Source 复用 `query_by_route` 与标准航段模型。网页/API 可选
  `query_engine=flyclaw`，仍使用现有实验任务和参考结果存储，不进入正式报价。
- 新增“准备登录态→人工确认→连续查询”的常驻会话流程：默认官网表单、等待人工和
  `session_mode=persistent`，跨任务复用同一项目 Chrome、持久档案、上下文和页面。
  空结果或解析不确定不再直接销毁安全会话；验证未解除、取消、超时或访问受限仍清理。
- 支持显式恢复仅本机加密的登录态备份。备份使用项目主密钥和 Fernet，不写明文，
  仅处理国航白名单域；关闭浏览器不删除备份，恢复后仍需人工确认，不用于跳过验证码。
- 新版单程探测入口，明确机场码与日期校验；不把往返、多程、多人数悄悄降级。
- 独立 CLI `airchina-probe`，不添加监控任务、不启用 provider、不写价格数据库。
- 识别人工验证、HTTP 拦截、非预期页面；一次导航，不重发查询、不换后端绕过限制。
- 默认只保存白名单诊断字段，不记录原始 URL 查询参数、异常详情、cookies、
  网络响应、账号或 API key；不读取/解密任何平台凭据。
- 可显式等待用户自行处理页面、可显式保存本地可见文本/截图。
- 阻止旧的通用价格提取入口把国航日历价或无关数字写成报价。
- 离线回归测试。测试文本是合成场景，**不是国航真实报价样本**。
- 新增脱敏的真实公开列表样本 `tests/fixtures/airchina_visible_oneway.json`：
  2026-10-30 人工验证后，通过同一个只读 DOM 采集器取得；
  仅包含机场、日期、航班/时间、舱位列与不含税起价，不包含账号、cookies、
  请求头、网络响应、挑战内容或脚本。解析测试在真实样本上变异错误场景。
  原有 probe 测试文本仍是合成场景，不得混称真实查价测试。
- 新增 `airchina_expanded_economy.json` / `airchina_expanded_business.json`：
  同一公开航班的两种展开产品样本，不包含身份信息、会话或网络凭据。
- 显式 `--flight-no` 才展开一个航班的具体舱等，始终不点击预订；
  已展开不重复点击，等待期间仅有界读取 DOM，不重发搜索。

`airchina` 正式 handler 已开启（`has_handler=True`），配置中默认禁用、不参与甩尾查询；
只有用户在「设置」显式开启国航并加入航线 `providers` 后才进入正式监控，且始终受查询门禁
（串行锁、启动间隔、验证/限流熔断）约束。实验任务通过独立入口运行，写实验存储、不写正式快照。
已有携程/飞猪查询代码不受影响。没有伪造尚未观察到的官方响应字段、税费或接口。

## 探测使用

用实际将来的日期运行（下面日期仅为本次测试样例，过期后需更换）：

```sh
python main.py airchina-probe --origin PEK --destination SHA --date 2026-11-10
```

允许自己在浏览器中处理验证/提示，并保存用于开发解析器的本地可见证据：

```sh
python main.py airchina-probe --origin PEK --destination SHA --date 2026-11-10 \
  --manual-wait-seconds 180 --capture-visible-page
```

单个航班产品查询（不点击预订）：

```sh
python main.py airchina-probe --origin PEK --destination SHA --date 2026-11-10 \
  --flight-no CA1549 --cabin economy --manual-wait-seconds 180
```

`--cabin` 当前只允许 `economy` / `business`。未指定 `--flight-no` 时仍只读列表。
这是本机项目浏览器的入口；应用内浏览器中完成验证不意味着项目 Chrome profile
也已通过，可能需要再次人工处理。不会复制 cookies 或验证凭据。

CLI 人工等待结束后重新分类页面；可读取时有界等待稳定 DOM，再关闭诊断上下文。
不会自动点击挑战或预订按钮。网页实验任务则等待显式人工继续信号。
默认使用项目配置的浏览器后端并强制有界面的浏览器；需要时可加 `--backend chrome`。
现有 `inspect-page --provider airchina` 也改走专用探测流程（采用配置中的航线；
仅接受单程 1 成人）。使用 `airchina-probe` 可避免改动配置中的监控航线。

- 输出：`runtime/airchina_probes/<唯一目录>/report.json`。
- 退出码 **2**：探测结束但查询能力尚未验证，不代表查价成功。
- `query_page_unverified` 也不是“已查到航班”，更不是“无票”。
- `reference_fares_observed` 表示读取了符合本次条件的可见不含税起价，
  仍不是正式查价成功。诊断报告 `reference_preview` 给出绑定行程的参考数据。
- `fare_products_observed` 表示 `product_preview` 已读取指定航班的具体票价产品，
  仍不包含税费总价或最终库存。退出码保持 2，不冒充完整查询能力已验收。
- 不操作官网的舱位/航司/中转筛选；`filters_applied=false` 指平台筛选未应用。
  参考解析器会在已读到的行中按舱位/营销航司筛选；仅支持单程 1 成人、
  `any` / `direct_only`，其他条件显式返回不支持。只采样，不代表全量。
- 可见文本/截图可能包含已登录账号信息，仅在显式开启 capture 后保存；
  应始终留在已忽略的 `runtime/`，不得提交 GitHub。分享样本前人工脱敏。
- 此命令不会自动提交运输提示确认、登录、验证或购票操作。
- 修改示例配置不会覆盖本机 `config.json`；探测本身不使用旧 URL 模板。

## 阶段验收门槛

### P0：固定航线查询（单程直飞不含税起价已接入正式监控，含税结算与往返仍待样本）

已完成：

1. 专用航班卡片 DOM 解析与上下文强校验：航班号、三字机场码、日期、时间、舱位列、人数、
   币种与「每成人不含税起价」口径绑定在同一个报价中；不依赖页面任意数字兜底，无结果标记与解析不确定分开归类。
2. 正式监控 handler 注册与默认禁用：开启后支持多平台航线并列查询、中文阶段进度、正式快照写入、
   会话复用、舱等/航司筛选、口径隔离的目标价与降价提醒，以及安全验证原地续读恢复闭环（有集成测试与离线 Chrome smoke）。
3. 不支持的请求（往返、多程、>1 人、`BJS` 聚合码、>365 天日期、`transfer_only`）显式拒绝并在表单提示，绝不静默降级。

尚待真实官网样本与验收：

1. 往返/联程页真实 DOM 与价格口径样本（未验证前不开放，不两单程相加）。
2. 含税结算总价/税费明细与真实库存样本（未验证前列表价仅作不含税起价，不冒充含税到手价）。
3. 真实滑块验证通过率与长期无人值守稳定性（程序不破解验证码，触发验证即引导人工恢复）。

### P1：固定候选城市甩尾复核

以 P0 通过且取得完整 A-B-C 联程报价为前提：

- 查询 A→C 的联程结果并校验经 B；不得用两张单程票简单相加冒充联程报价。
- 验证两航段、跨日、营销/承运航司、混舱、机场衔接与含税口径。
- 独立进度、预算、断点和失败；人工验证暂停；无结果不视为全量无票。
- 仅候选城市，不假定官网有开放目的地能力。

### P2：可选三平台查询

以 P1 通过为前提：

- 新 API 使用 `providers: ["ctrip", "feizhu", "airchina"]`，
  兼容已有 `provider="both"` 的携程/飞猪历史任务。
- 由能力注册表生成平台多选 UI，不继续扩展 `both/three/all` 枚举。
- 人工验证继续操作按子任务定向，不再绑定携程一个平台。
- 国航会话、限流和失败与其他平台隔离；选择性续跑/重试保持各自检查点。
- 结果保留来源和价格口径，不跨平台错误去重、不直接宣称平台价差可比。

## 测试

```sh
python -m pytest tests/test_airchina_probe.py tests/test_airchina_parser.py tests/test_airchina_products.py tests/test_provider_registry.py \
  tests/test_query_service.py tests/test_route_service.py -q
```
