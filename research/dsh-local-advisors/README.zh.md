# DSH local advisors

[English](README.md) | 中文

Provider Advisor 和 Efficiency Auditor 根据现有 DSH 元数据生成可重复运行的本地报告。它们不调用模型、不编辑 profile、不更改路由，也不写入会话存储。

## 输入和输出

两个分析器共用一种聚合数据格式，读取 DSH 会话存储、Phase 1 的 `telemetry.jsonl`、可选的本地 generation 导出或 Phase 2 成本观察器日志、可选的粗粒度质量计数，以及公开 provider 快照。它们不会上传会话元数据或 generation ID。

会话文件通过 `zstd -dc` 或作为普通 JSONL 读取。分析器只在内存中短暂保留工具参数和工具结果文本，用于计算完全相同的调用签名、结果长度和匹配的工具耗时。输出不会包含参数散列、session ID、generation ID、提示词、推理文本、标题、结果文本或文件路径。

报告和通知状态保存在当前用户专属的目录中，目录权限为 `0700`，文件权限为 `0600`。默认输出目录为 `~/.local/state/dsh-local-advisors`，该目录与 DSH runtime 和 Session 存储分开。若会话根目录、会话文件、输出目录、遥测文件、质量文件、generation 导出或成本观察器日志并非私有且归当前用户所有，程序会拒绝处理。

## Provider Advisor

仅针对明确提供的公开 model ID 刷新公开 provider 元数据。请求只会将该公开 model ID 发送到 OpenRouter 的公开 endpoint catalog；请求不包含 API key 或 DSH usage 数据。

```sh
python3 research/dsh-local-advisors/dsh_advisors.py fetch-market \
  --model synthetic/public-model \
  --out ~/.local/state/dsh-local-advisors/market.json
```

只有在每次调用都报告输入、输出、缓存读取和缓存写入用量时，Advisor 才会将指定模型的实测 token mix 应用到当前各 endpoint 价格。DSH 用量中的 `inputTokens` 表示未缓存输入；缓存读取和缓存写入 token 会作为单独计价部分加入。OpenRouter 的 `prompt_tokens` 包含缓存读取和缓存写入 token，因此计算未缓存输入时会从中减去这两部分。经验 Provider 排名要求从本地已有的 `generations.jsonl` 导出或 Phase 2 成本观察器日志中按 Session response ID 关联实际账单；排名使用每笔已计费调用的成本，因此单纯的调用量不会改变 Provider 排名。Advisor 不会获取 generation ID，也不会用本地费率推算实际账单成本。

只有当确切的 provider/model 至少有 30 次已观测调用、最近 28 日内至少有 30 条粗粒度质量结果且接受率不低于 95%、实际账单覆盖率不低于 90%、已观测延迟、已知速率限制、当前可用、量化级别达到 fp8 或更高、支持工具调用、已记录的公开策略明确禁用 provider 和 OpenRouter 的训练及提示词留存，并具有 verified ZDR 时，endpoint 才会进入经验排名。公开数据策略是 provider 元数据，不构成合同保证。

OpenRouter 公开的 uptime、latency 和 throughput 字段会一并纳入。每个 provider/model 的已观测延迟 p95 使用确定性抽样，每个组合最多基于 512 个耗时值估算。

通过隐私和功能检查但尚未达到工作负载资格要求的 endpoint 会单独列为反事实成本候选。其估算成本不能证明质量、实际缓存行为、速率限制或在线性能。未知字段会继续保持未知，不会通过经验资格检查。提供先前快照后，报告会发现已资格 provider 的排名变化、重要价格变化和新的安全合格 endpoint。如果同一遥测调用同时存在实际账单和本地估算，且差异至少为 5%，程序会生成去重告警。

Endpoint 列表和排名用于成本与证据比较。列入其中不代表推荐、认证或保证。

为兼容 Provider Economics 研究，`--market` 也接受其本地 `data/sources` 目录，前提是其中包含 `or_endpoints.json` 和 `all_providers.json`。此处不会复制该研究的报告或来源数据集。

## Efficiency Auditor

Auditor 读取持久化 Session 事件和现有本地遥测。它会报告缓存读取和推理 token 的已报告数与缺失数、可用时的实际账单、同一遥测记录中同时存在的本地费率偏差、有界重试活动、工具结果大小、匹配的工具耗时、完全相同的工具调用签名、压缩摘要、重复 subagent 模式，以及存在实际账单时按 subagent 或辅助用途汇总的辅助模型成本。报告前会将推理强度标签归一到固定集合。每个 Session 的重复签名和待匹配工具耗时记录最多跟踪 10,000 条；达到上限后，报告会标记受影响的计数不完整。

它比较最近完整的 7 个 UTC 日与之前 7 日，并包含最近 28 日窗口。每个 7 日窗口至少有 100 次调用且缓存命中率下降 5 个百分点时，才会生成缓存告警。金额估算使用当前公开 endpoint 价格，并标记为反事实估算。Session 日志有记录时，重试和工具建议会报告实测 token 或耗时；无法匹配实际账单成本时，成本保持未知。

重复工具调用签名和重复 subagent 模式只是供人工复核的信号，不能证明存在浪费。报告根据证据和预期经济影响排列建议，并列出质量风险和实现工作量。分析器不会自动应用建议。

## 合并分析

```sh
python3 research/dsh-local-advisors/dsh_advisors.py analyze \
  --market ~/.local/state/dsh-local-advisors/market.json \
  --previous-market ~/.local/state/dsh-local-advisors/market-previous.json \
  --generations ~/.local/state/dsh-provider-economics/generations.jsonl \
  --quality ~/.local/state/dsh-local-advisors/quality.jsonl \
  --output-dir ~/.local/state/dsh-local-advisors
```

合并命令默认运行两个模块。传入 `--module provider-advisor` 或 `--module efficiency-auditor` 时只会写入对应模块的报告部分；两个模块共用同一份本地 Session 和遥测聚合数据。

传入 `--cost-observer PATH` 可读取现有的私有 Phase 2 观察器文件或私有日志目录。分析器会处理已完成响应中的成本、provider、model 和 generation ID 字段；会忽略请求散列，也不会启动观察器。已计费的非 2xx 响应会与成功响应分开报告，并计入已知总成本；若失败响应缺少成本数据，该 provider 不会进入经验排名。

质量文件每个 model/provider 只包含一条汇总记录，其中有 `samples`、`accepted` 和 ISO 日期格式的 `observedAt`；不得包含任务文本或 session ID。在存在本地且有文档说明的质量标注流程之前，请省略该文件。generation 导出和 Phase 2 观察器日志都是可选的只读输入；此命令不会运行 `fetch_generations.py`，也不会启用观察器。

CLI 会输出本地摘要；出现新的市场或账单告警时返回退出码 `3`。默认静默期为 7 日，相同告警在此期间不会重复报告。准备好的 `systemd/` 用户单元每 15 分钟运行一次审计，并每 24 小时刷新公开市场元数据；它们只是源文件，分析器不会安装或启用它们。

价格对比会将每个公开 endpoint 的费率应用于同一组本地已计费请求，且只使用用量字段和账单都完整的请求。它会分别计算未缓存输入、缓存读取、缓存写入、输出和请求费用。缺失的 token 类别会继续视为缺失。这些估算无法证明缓存行为相同，也不能用于确认 provider 资格或任务质量。

报告还会按 prompt/output 大小区间比较价格。每个区间使用自身完整的 token mix，并在 endpoint 估算旁显示已观测 provider 组合的账单。报告会将推理 token 作为输出的一部分报告，不重复计费。

首次运行监控时，账单台账会从观察器仍保留的日志开始记录。首次记录前已轮转删除的日志无法恢复；后续检测到的轮转缺口会显示在报告中，并触发去重后的本地告警。

## 本地监控准备

`run-monitor.py market` 只会将公开 model ID 发送到 OpenRouter 的公开 endpoint catalog。`run-monitor.py audit` 读取已有 Session 文件、Phase 1 遥测和 Phase 2 成本观察器日志，更新私有的汇总账单台账，生成本地报告，并在出现新的去重发现时发送通用桌面通知。审计任务不需要网络。两个任务都不会读取 credentials，也不会启动推理。

审计服务使用独立网络命名空间，只读挂载 DSH 输入，并且只对 advisor 状态目录进行读写挂载。市场服务仅为获取公开元数据开放网络访问，只读挂载 advisor 代码，并且只对 advisor 状态目录进行读写挂载。两个服务都使用最小化进程环境和资源限制。

审核通过后准备本地启用时，将本目录复制到 `~/.local/libexec/dsh-local-advisors`，以 `0700` 权限创建 `~/.local/state/dsh-local-advisors`，并将 `systemd/` 中的四个单元文件安装到 `~/.config/systemd/user/`。然后运行 `systemctl --user daemon-reload` 并启用审计和市场定时器。本次仓库变更不会安装、重新加载或启用这些单元文件。

回滚时运行 `systemctl --user disable --now dsh-local-advisors-audit.timer dsh-local-advisors-market.timer`，从 `~/.config/systemd/user/` 删除四个单元文件，再运行 `systemctl --user daemon-reload`；若不再需要，也可删除代码副本。除非操作员主动删除，报告和汇总账单台账会保留在私有状态目录中。

## 限制

Phase 1 telemetry 插件本身不会记录 provider 实际账单。同一遥测行中的账单数据可支持 Auditor 比较本地费率，但若没有精确的 Session response ID 关联，就不能用于确认 Provider 排名。若没有现成的 generation 导出或 Phase 2 观察器日志，Advisor 会将经验账单成本标为缺失。它不会调用 OpenRouter 的 generation-details endpoint 补查历史成本。

会话数据、generation ID 和本地报告仅保留在本地分析进程和私有状态目录中。公开市场刷新只读取公开 endpoint 和 provider 策略元数据，不会执行推理。

运行确定性的合成测试：

```sh
cd research/dsh-local-advisors
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v test_dsh_advisors.py
```
