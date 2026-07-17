<div align="center">

# bStock Funding Carry Engine

**面向 Binance bStock 现货与美股永续合约的 Paper-first、失败关闭型资金费套利引擎。**

简体中文 · [English](README.md)

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![License MIT](https://img.shields.io/badge/License-MIT-2F855A?style=flat-square)
![Default Paper](https://img.shields.io/badge/Default-Paper-475569?style=flat-square)
![Live Gated](https://img.shields.io/badge/Live-Fail--closed-B91C1C?style=flat-square)

</div>

> [!WARNING]
> 这是实验性交易软件，不是收益产品。实盘默认关闭；只有严格 Paper 证据、人工批准、
> 代码与配置匹配、签名账户预检和 Canary 限额全部通过后，实盘入口才可能放行。

## 项目用途

引擎在 Binance 上寻找如下配对 Carry 机会：

- 买入 `TSLAB/USDT` 一类 bStock 现货；
- 做空对应的 USDT 本位美股永续合约，如 `TSLA/USDT:USDT`；
- 只有预计资金费在扣除全部建模成本后仍为正，才持有并收取空头侧正资金费；
- bStock 留在统一账户中，但内部估值必须先读取官方抵押率，再额外乘以 50% 折扣。

交易对从实时交易所元数据动态发现。引擎把以 `B` 结尾的现货基础资产映射到去掉该后缀
的永续合约，先排除跨市场类型，并要求两边价格通过宽幅同价检查，之后才视为 bStock 候选；
两条腿还必须通过交易规则、深度、历史和新鲜度检查。产品可用性与司法辖区资格可能变化，
使用前请查看最新的
[Binance bStocks 说明](https://www.binance.com/en/academy/articles/what-are-bstocks-a-guide-to-tokenized-stocks-on-binance)、
[美股永续说明](https://www.binance.com/en/academy/articles/how-to-trade-stock-perpetual-contracts-on-binance)
和 [API 目录](https://developers.binance.com/en/docs/catalog)。

## 策略流程

```mermaid
flowchart LR
    A["发现活跃 XYZB/USDT 现货"] --> B["匹配 XYZ/USDT 美股永续"]
    B --> C["校验规则、新鲜度、深度与历史"]
    C --> D["预测未来 24 小时资金费"]
    D --> E["扣除手续费、冲击、退出储备与基差风险"]
    E --> F{"净收益 > 0 且净边际 >= 10 bps？"}
    F -- 否 --> G["记录拒绝原因"]
    F -- 是 --> H["按预计净 USDT 排序，最多选 Top 3"]
    H --> I["先买现货"]
    I --> J["仅按现货实际成交量做空"]
    J --> K["监控 uniMMR、净收益、资金费和对冲健康"]
    K --> L{"双确认退出或触发风险退出？"}
    L -- 否 --> K
    L -- 是 --> M["先平永续，再卖现货"]
```

## 硬风控边界

配置可以更保守，但不能突破以下硬上限。

| 控制项 | 强制行为 |
|---|---|
| 常态单腿上限 | 500 USDT |
| 同时持仓 | Top 3 |
| 永续杠杆 | 最高 2×；开仓前设置并回读确认 |
| 内部抵押品 | 官方抵押率 × 50%；缺失、为零、过期或无效一律按零计 |
| 开仓门槛 | 扣除成本后净收益为正，且至少 10 bps |
| 行情最大年龄 | 10 秒 |
| 单腿暴露时限 | 5 秒；最多补单一次，失败即回滚 |
| 对冲误差 | 最高 0.5%，并容许一个数量步长 |
| Paper 验收 | 连续 72 小时、3 个完整周期、6 次资金费结算及全部严格检查 |
| 首次实盘 Canary | 1 个仓位、每腿 100 USDT |

账户级 `uniMMR` 规则是确定性的：

| 内部等级 | 动作 |
|---|---|
| `uniMMR >= 3.0` | 在其他门禁也通过时正常运行 |
| `2.5 <= uniMMR < 3.0` | 冻结新开仓 |
| `2.0 < uniMMR < 2.5` | 从预计净收益最低的自有仓位开始减仓 |
| `uniMMR <= 2.0` 或交易所紧急事件 | 优先退出策略自有仓位 |

引擎不会建议修改外部仓位。目标交易对上已有非策略仓位时，新开仓会被阻断。

## 五分钟启动 Paper

要求：Python 3.11 或更高版本，并能访问 Binance 公共行情接口。

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
cp config/config.example.yaml config/config.yaml
bstock-funding-carry scan --config config/config.yaml --json
bstock-funding-carry run --config config/config.yaml --mode paper --once
bstock-funding-carry status --config config/config.yaml
```

`scan` 只读取公共行情。`run --mode paper` 使用与实盘相同的状态机，但按当前订单簿深度、
配置延迟和额外滑点模拟 IOC 成交，不需要 API 密钥。

持续收集验收证据：

```bash
bstock-funding-carry run --config config/config.yaml --mode paper
```

使用 `Ctrl-C` 停止。每个数据库只能运行一个进程。如果本地已有未终结状态，程序会失败关闭，
要求先查看 `status`，不会冒险重复下单。

## 配置说明

加载顺序是 YAML，然后仅应用允许的环境变量覆盖。YAML 中的金融数值使用带引号的十进制字符串。

<details>
<summary><strong>完整配置参考</strong></summary>

| 配置键 | 公开默认值 | 含义 |
|---|---:|---|
| `run_mode` | `paper` | `paper` 或 `live`；`run` 命令会传入所选模式 |
| `database_path` | `data/bstock_funding_carry.db` | SQLite 审计账本 |
| `report_directory` | `reports` | Markdown 与 JSON 报告目录 |
| `strategy.scan_interval_seconds` | `60` | 扫描最小间隔 |
| `strategy.market_data_max_age_seconds` | `10` | 可接受的最大行情年龄 |
| `strategy.target_notional_usdt` | `100` | 每腿目标名义价值 |
| `strategy.capital_budget_usdt` | `1500` | 明确的策略总预算 |
| `strategy.max_positions` | `3` | 最大配对仓位数 |
| `strategy.max_notional_per_leg_usdt` | `500` | 常态单腿上限 |
| `strategy.min_net_edge_bps` | `10` | 扣除成本后的最低边际 |
| `strategy.funding_history_size` | `21` | 预测使用的已结算资金费数量 |
| `strategy.funding_half_life_settlements` | `3` | 加权中位数衰减参数 |
| `strategy.basis_history_days` | `14` | 小时级基差回看天数 |
| `strategy.live_minimum_basis_history_days` | `7` | 实盘所需完整基差历史 |
| `strategy.exit_slippage_floor_bps` | `5` | 最低退出滑点储备 |
| `risk.max_perpetual_leverage` | `2` | 硬杠杆上限 |
| `risk.internal_collateral_multiplier` | `0.50` | 官方折扣后的额外乘数 |
| `risk.entry_uni_mmr` | `3.0` | 开仓阈值 |
| `risk.freeze_uni_mmr` | `2.5` | 冻结/减仓目标 |
| `risk.emergency_uni_mmr` | `2.0` | 紧急阈值 |
| `risk.max_hedge_mismatch_ratio` | `0.005` | 最终配对误差上限 |
| `risk.max_one_leg_seconds` | `5` | 最大单腿暴露时间 |
| `execution.max_slippage_bps` | `20` | IOC 价格保护范围 |
| `execution.paper_extra_slippage_bps` | `2` | Paper 额外成交惩罚 |
| `execution.paper_latency_ms` | `250` | Paper 执行延迟 |
| `execution.hedge_retry_count` | `1` | 对冲补单次数上限 |
| `live.enabled` | `false` | 显式实盘开关 |
| `live.capital_budget_usdt` | `0` | 明确实盘预算；零即关闭 |
| `live.approval_manifest_path` | `data/live-approval.json` | 人工批准清单 |
| `live.canary_promotion_path` | `data/live-promotion.json` | 人工晋级清单 |
| `live.canary_max_positions` | `1` | 晋级前仓位上限 |
| `live.canary_notional_per_leg_usdt` | `100` | 晋级前单腿上限 |
| `notifications.wecom_enabled` | `false` | 企业微信通知开关 |

</details>

以下环境变量绝不写进 YAML：

| 环境变量 | 用途 |
|---|---|
| `BINANCE_API_KEY` | 签名统一账户访问 |
| `BINANCE_API_SECRET` | 请求签名；对象表示和错误中会脱敏 |
| `WECOM_WEBHOOK_URL` | 可选企业微信机器人 |
| `RUN_MODE` | 进程级 `paper` 或 `live` 显式覆盖 |

程序不会自动加载 `.env`。请通过进程管理器、Shell 或密钥系统导出变量，绝不要提交已填充的
`.env` 文件。

## 预计净收益模型

候选按预计净 USDT、净基点、名义流动性依次排序。未来 24 小时估值为：

```text
预计资金费收入
- 现货与永续开仓手续费
- 预留现货与永续平仓手续费
- 可执行开仓价格冲击
- 当前反向平仓冲击（最低预留 5 bps）
- 重叠 24 小时基差不利变动的第 95 百分位
= 未来 24 小时预计净收益
```

最近一期只使用交易所当前资金费观测；后续期次使用最多 21 个已结算观测的指数加权中位数，
避免把一次尖峰复制到整个预测区间。负资金费不会被截断。

无凭证模式使用保守的后备费率：现货 Taker 10 bps、永续 Taker 5 bps。项目没有声称已验证
你的账户费率等级；只有实测账户费率并保持全成本测试后，才应修改实现。

## 开仓、对冲与退出

开仓先做现货。引擎先持久化订单意图，再提交带价格保护的 IOC 现货单，并强制
`NO_SIDE_EFFECT`（禁止自动借币）；随后只按现货实际成交量做空。对冲最多补单一次。对冲不完整、
误差过大或超过五秒都会触发回滚。

常规退出先平衍生品：用 `reduceOnly` 买回永续，再卖出现货。这样第二条腿延迟时只会暂时保留
现货多头，而不是形成意外裸空。

预计未来 24 小时净收益连续两次健康检查不大于零时触发常规退出。最近一期预计资金费连续两次
为负时也会退出，并在结算前获得更高优先级。过期或失败检查会重置确认；风险退出无需双确认。

## 严格 Paper 验收

生成配套 Markdown 和 JSON 报告：

```bash
bstock-funding-carry report --config config/config.yaml
```

只要以下任一条件未通过，命令就返回非零退出码：

1. 至少连续健康运行 72 小时，且没有过大的心跳间隔；
2. 至少三个完整的开仓到清仓周期；
3. 至少六条已结算资金费记录；
4. 按成交价格、手续费和资金费计算的聚合净收益为正；
5. 超过五秒的未解决单腿暴露事件为零；
6. 未解决的状态、幂等、恢复或未知订单事件为零；
7. 强制 normal/freeze/reduce/emergency 风险场景全部通过。

可查看经过脱敏、故意保持 FAIL 的格式示例：
[`docs/examples/acceptance-report.example.md`](docs/examples/acceptance-report.example.md) 及对应
[`JSON`](docs/examples/acceptance-report.example.json)。示例文件不能用于实盘批准。

## 实盘双锁与 Canary

实盘需要同时满足以下全部条件，而不只是提供 API 密钥：

1. 在私有配置中设置 `live.enabled: true` 和正数 `live.capital_budget_usdt`；
2. 完成严格 Paper `PASS` 报告；
3. 人工把该报告绑定到干净的 Git 版本、实际源码摘要与非敏感配置摘要；
4. 使用仅具备必要读取/交易权限、无提现权限的统一账户 API 密钥；
5. 通过签名账户、抵押率、杠杆、数据库、Stream 能力和外部仓位预检；
6. 人工晋级前始终限制在 1 个仓位、每腿 100 USDT。

```bash
export BINANCE_API_KEY='...'
export BINANCE_API_SECRET='...'

bstock-funding-carry approve-live \
  --config config/private-live.yaml \
  --report reports/acceptance-<timestamp>-<digest>.json

bstock-funding-carry run \
  --config config/private-live.yaml \
  --mode live
```

`approve-live` 会拒绝 FAIL 或被修改的报告、任何受跟踪工作区改动，以及源码、配置或 Git 版本
不匹配。首次 Canary 完整往返不会自动放大仓位：

```bash
bstock-funding-carry promote-live \
  --config config/private-live.yaml \
  --position-id live-<underlying>-<id>
```

晋级会验证开仓到清仓的状态历史、无 unknown/rejected 订单、无未解决标的事件，以及相同的批准/
配置绑定。即使开仓批准过期，策略自有的风险减仓订单仍可执行。

## CLI 参考

| 命令 | 用途 | 是否需要凭证 |
|---|---|---|
| `scan` | 发现并排序公共行情候选 | 否 |
| `run --mode paper` | 按计划模拟配对执行 | 否 |
| `status` | 查看数据库完整性和恢复计数 | 否 |
| `report` | 生成严格 Markdown/JSON 验收文件 | 否 |
| `approve-live --report ...` | 人工绑定 Paper PASS | 不调用签名交易接口 |
| `promote-live --position-id ...` | 清洁 Canary 后人工解除覆盖限额 | 不调用签名交易接口 |
| `run --mode live` | 带门禁的签名执行 | 是 |

使用 `bstock-funding-carry <command> --help` 查看准确参数。

## 架构与审计账本

```text
src/bstock_funding_carry/
├── binance/      公共行情、签名 PAPI 适配器、Portfolio Margin Stream
├── strategy/     交易对发现、资金费预测、预计净收益模型
├── risk/         抵押折扣、账户等级、压力开仓检查
├── engine/       Top 3 分配、运行器、状态机、配对执行
├── brokers/      统一 Paper/Live IOC 接口与实盘门禁
├── storage/      版本化事务 SQLite 账本
├── reporting/    严格验收、摘要、批准、Canary 晋级
└── notify/       有界重试、密钥安全的企业微信通知
```

SQLite 记录决策、心跳、状态迁移、订单意图、交易所结果、成交、资金费、风险快照、事件、报告、
批准和晋级。Client order ID 唯一，事件幂等，订单意图在交易所请求前提交。POST 超时记为
`UNKNOWN`，任何重试前必须按 client order ID 对账。

用户数据流使用 CCXT 自带的 CCXT Pro 能力。Stream 异常会把健康状态标为 degraded 并冻结新开仓，
REST 对账和自有仓位风险退出仍保留。Binance 还记录了统一账户
[`riskLevelChange`](https://developers.binance.com/legacy-docs/derivatives/portfolio-margin/user-data-streams/Event-riskLevelChange)
事件，项目会将其规范化后交给紧急风控策略。

## 恢复边界

账本提供未知订单和未终结仓位查询。单进程运行期间，部分成交、一次补单、回滚、重复事件抑制和
显式恢复状态会自动处理。启动时，如果公开 CLI 发现未解决本地状态，就会拒绝提交新订单；应先按
client order ID 对账交易所再重启。项目没有声称支持自动跨进程接管。

不要手工修改 SQLite 来强制 PASS 或批准。批准摘要绑定不可变报告、干净的 Git 版本、实际源码
摘要和策略相关配置。

## 验证状态

| 检查项 | 公开仓库状态 |
|---|---|
| 单元/故障测试、Lint、严格类型、包构建 | **VERIFIED 2026-07-17**：本地 Ruff、严格 MyPy、101 项测试、sdist 与 wheel 全部通过 |
| 无凭证公共扫描 | **VERIFIED 2026-07-17**：发现 38 个后缀映射；`AR`、`B` 两个误匹配被同价检查拒绝；当时全成本边际下无开仓，最终候选数会随行情新鲜度变化 |
| 签名统一账户只读预检 | **UNVERIFIED（未验证）** |
| 账户级 bStock 抵押资格/抵押率 | **UNVERIFIED（未验证）** |
| 连续 72 小时严格 Paper 门禁 | **UNVERIFIED（未验证）** |
| 首次实盘 Canary 与晋级 | **UNVERIFIED（未验证）** |

代码或单元测试通过，并不会自动证明任何账户相关检查已验证。

## 开发与验证

```bash
python -m pip install -e '.[dev]'
ruff check .
mypy src
pytest
python -m build
git diff --check
```

测试只使用公共夹具和 Fake，不会发送真实订单。更多信息见 [`CONTRIBUTING.md`](CONTRIBUTING.md)、
[`SECURITY.md`](SECURITY.md) 和实现
[`设计文档`](docs/superpowers/specs/2026-07-17-bstock-funding-carry-engine-design.md)。

## 安全

- API 密钥和 Webhook URL 必须留在 Git 之外；受跟踪示例只包含变量名。
- 关闭交易密钥的提现权限，并使用账户允许的最小权限集。
- 日志、报告、SQLite、批准清单和截图都应视为账户敏感数据。
- 一旦怀疑泄露，立即撤销并轮换密钥。
- 部署前复核 Binance 最新 API/产品文档，因为端点、标的、杠杆档位、抵押率和地区资格可能变化。

安全问题请按 [`SECURITY.md`](SECURITY.md) 的流程私下报告。

## 许可证与免责声明

项目使用 [MIT License](LICENSE) 发布。

本软件按“原样”提供，不作任何保证。它不保证盈利、Delta 中性、流动性、资金费收入、抵押资格、
订单成交或免于强平。bStocks 不等同于直接持有股票；美股永续、代币化证券、杠杆、公司行动、基差
变化、预言机行为、交易所故障和司法辖区限制均可能造成重大或全部损失。法律资格、税务处理、交易所
条款、凭证、配置、监控及全部交易结果均由使用者自行负责。
