# Keithley 6517B High Resistance

这是使用 **Keithley 6517B** 内置 V-source，以 force-voltage / measure-current
（FVMI）方式测量两线高电阻的 Beta Measurement Module。模块读取实际 V-source 和电流，
使用 `R = V / I` 计算电阻。

尚未用真实 6517B、高压测试夹具、联锁、GPIB 控制器和样品验证，因此版本保持
`0.1.0b3`。自动化 fake-instrument 测试不能替代高压安全认证。


<!-- sequence-guide:start -->
<a id="sequence-guide"></a>
## 运行总图与指令分图

总图先定位 A—D 阶段，分图按当前代码列出指令、读回条件、等待和异常去向。图中的参数来自现场配置或本次 Apply；长指令换行只为排版，垂直距离不表示真实耗时。

![运行总图](docs/sequence-overview.svg)

| 入口 | 分图 | 重点 |
| --- | --- | --- |
| A | [连接与配置](#sequence-a) | Apply 连接、识别、建立关闭基线并写入及回读设置 |
| B | [序列准备](#sequence-b) | run_start 核对配置和偏置状态 |
| C | [单次测量](#sequence-c) | 设置核对 → 开输出 → 等待 → 读取 → 行边界处理 |
| D | [结束与关闭](#sequence-d) | run_end 按配置确认；异常与 close 请求关闭 |

### 时间与连接边界

| 类型 | 当前值或来源 | 检查含义 |
| --- | --- | --- |
| 配置等待 | settle_seconds，默认 1.0 s | 打开所需输出并回读后、正式取数前等待；不是命令之间的统一间隔。 |
| I/O 超时 | io_timeout_seconds，默认 3.0 s | 每次通信的等待上限；Apply 会检查调用预算。 |
| 仪表参数 | nplc | 积分参数；与电网频率有关，不能直接当作软件 sleep。 |

行间关闭和序列结束关闭是两个独立开关，默认均开启。关闭任一开关后仍需回读确认输出；异常和 Disable 走关闭路径。run_end 的保留分支按设置及状态执行，不能把 Stop 一概画成无条件断电。

除明确标出的等待外，不假定驱动存在统一命令间隔；未增加 sleep 不表示 I/O 耗时为零。

<a id="sequence-a"></a>
### A：连接与配置

![A：连接与配置](docs/sequence-a.svg)

Apply 连接、识别、建立关闭基线并写入及回读设置。

- **A01 · 安全连接**：型号必须为 6517B；重新 Apply 在旧连接上先请求安全态。
- **A02 · 高压源与电流表配置**：RLIM OFF 避免内部 1 MΩ 串联电阻进入 V/I；METER-CONNECT 必须为 ON。
- **A03 · 核对并回到安全态**：源电压与读回设置一致、输出 OFF、Zero Check ON 后才记录 Apply 成功。

<a id="sequence-b"></a>
### B：序列准备

![B：序列准备](docs/sequence-b.svg)

run_start 核对配置和偏置状态。

- **B01 · 已应用配置**：默认先执行 D 的关闭确认；允许跨序列保留时先只读状态，避免制造不必要的断电。
- **B02 · 核对配置**：只有实际设置仍与 Apply 一致，才标记 sequence_active；2614B 还要求未启用通道保持关闭。

<a id="sequence-c"></a>
### C：单次测量

![C：单次测量](docs/sequence-c.svg)

设置核对 → 开输出 → 等待 → 读取 → 行边界处理。

- **C01 · 最后确认**：这两项接线条件在真正打开高压前再次核对。
- **C02 · 偏置与读数**：READ,STAT,VSOUR 允许状态字附在读数字段末尾；按返回电压、电流和 compliance 分类，此处不额外查错误队列。
- **C03 · 行边界**：任何通信或不确定输出状态都转入关闭路径。

<a id="sequence-d"></a>
### D：结束与关闭

![D：结束与关闭](docs/sequence-d.svg)

run_end 按配置确认；异常与 close 请求关闭。

- **D01 · standby**：即使此步失败，仍继续尝试 D02，最后合并报告安全确认失败。
- **D02 · zero check**：安全态必须同时满足输出 OFF 和 Zero Check ON。
- **D03 · 保留分支与关闭**：保留时 ON/OFF 与 ZCH 的组合也必须一致；未知状态不能跨序列留下。

### 代码与离线核对

协议与流程来源：[backend.py](backend.py)、[keithley_6517b.py](keithley_6517b.py)、[constants.py](constants.py)。

对应测试：[test_keithley_6517b.py](../../tests/test_keithley_6517b.py)。现有断言示例：

- `test_open_reads_registry_without_connection_or_high_voltage_writes`
- `test_apply_sets_and_verifies_meter_connect_in_safe_state`
- `test_output_can_remain_on_after_sequence_end_until_disable`
- `test_meter_connect_readback_failure_rejects_apply_and_closes`

2026-12-02，以本仓库 `main` 的 `1c69e3e` 和配套核心 `9748c93` 核对；module 仓库全套离线测试 **229 项通过**。这是全仓库的代码/假通讯验证结果，不是本型号的实机认证，也不是每条现场指令已验证的承诺。

<!-- sequence-guide:end -->

## 接线和固定 METER-CONNECT 条件

按 6517B 手册的 “Force voltage measure current - basic connections”：

- DUT 一端连接 `V SOURCE OUT HI`；
- DUT 另一端连接 `INPUT` triax 中心导体；
- `V-source LO` 必须通过 `METER-CONNECT` 在仪表内部连接到 `Ammeter LO`。

本模块不会把该连接做成可选设置。Apply Settings 固定发送
`SOUR:VOLT:MCON ON`，随后查询 `SOUR:VOLT:MCON?`；每次 Measure 打开 V-source
之前还会再次查询。任何读回不是 ON 的情况都是 Error，输出不会打开。

模块还固定发送 `SOUR:CURR:RLIM:STAT OFF` 并读回确认。该选项若为 ON，会在
`V SOURCE OUT HI` 串入 1 MΩ 保护电阻，直接用 V/I 会把它计入结果，不能代表 DUT
本身；因此它不作为可选设置保留前面板旧状态。

手册同时规定 V-source/Electrometer LO 相对机壳的最大共模电压为 500 V peak，并要求
危险电压使用安全屏蔽和联锁测试夹具。1000 V 档不等于可以省略联锁、屏蔽或额定电缆。
模块不提供绕过硬件联锁的命令；若仪表不能进入 operate，输出读回失败并中止 SEQ。

## 设置和硬件限制

- V-source range：100 V 或 1000 V；
- source voltage：不超过所选档位；
- hardware voltage limit：由 6517B 自己执行，必须不小于源值绝对值；
- current range：由 6517B 自动量程；
- NPLC 和 source settle 可配置。

手册给出的内置 V-source 普通电流限制为：100 V 档约 10 mA，1000 V 档约 1 mA。
模块读取 `SOUR:CURR:LIM:STAT?` 判断 current compliance。模块没有另加未经真实样品
验证的软件电压上限；这里的 voltage limit 是仪表自身的硬件配置。

## 生命周期和安全状态

- **Enable**：只读取核心已确认的 Measurement 资源表，不扫描 VISA、不连接。
- **Apply Settings**：连接、核对 6517B 型号，进入 standby，打开 zero check，配置并
  读回 V-source limit、METER-CONNECT、current measurement 和数据格式。
- **Measure**：本模块没有声明 `slots`，所以核心在每个逻辑槽位都调用一次
  `measure(slot, api)`；再次确认全部配置和 METER-CONNECT，关闭 zero check，进入
  operate，等待并读取。
- **Stop / Error / completed**：`run_end` 默认恢复 standby + zero check ON；取消 SEQ-end
  选项时保留上一条成功测量留下的 operate + zero check OFF。模块仍保持 Enabled。
- **Disable / 应用退出**：`close(api)` 确认上述安全状态后释放 VISA session。

通信或设置错误、METER-CONNECT 不确定、standby/zero-check 无法确认都属于框架 Error。
单次读数 overrange、current compliance 或无法计算电阻属于 Warning，SEQ 继续。

Settings 中的 `Return to standby + zero check after each DAT row` 默认勾选：每行完成后
回到 standby 并确认 zero check ON。取消勾选后，V-source operate 和 zero check OFF 会在
成功行之间以及 SEQ Pause 期间保持；每个逻辑通道行仍重新读取一次。

`Output OFF at SEQ end` 也默认勾选。只有同时取消两个选项，成功测量留下的连续偏置才会
跨过 `completed`、Stop 或 Error 的 `run_end`，并在下一次 SEQ 开始时保持不间断。该选项
不会主动打开原本处于 standby 的输出。Disable、重新 Apply、应用退出，以及 Measure
自身发生通信、配置或取消异常时，仍会恢复 standby + zero check ON。若同时启用四槽位
扫描模块，一条 `T Measure` 会产生四个独立 6517B 读数；没有扫描模块时只产生一个。

## DAT 状态码

| 状态码 | 含义 |
| --- | --- |
| `0` | 正常 |
| `1` | 读数 overflow/underflow、非有限或仪表哨兵值 |
| `2` | V-source current compliance |
| `3` | zero-check/out-of-limit/reference 等非正常状态，或电流为零 |

`StatusCode != 0` 时 `Resistance`、`Voltage`、`Current` 全部留空。正常行同时保存实际
V-source 电压和测得电流；DAT 中不写状态文字。

## 外部依赖

PyVISA 由主框架统一提供。Windows 还必须安装 NI-VISA、Keysight IO Libraries 等可用
VISA implementation；厂商 VISA 驱动不能由模块的 Python 依赖安装功能替代。
