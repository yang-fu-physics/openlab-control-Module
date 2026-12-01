# Keithley 2400 Resistance

这是面向 **Keithley Model 2400** 的 Beta Measurement Module。模块支持：

- 恒流源、测量电压并计算 `R = V / I`；
- 恒压源、测量电流并计算 `R = V / I`；
- 2-wire local sense；
- 4-wire remote sense。

尚未用真实 2400、GPIB 控制器和样品验证，因此版本保持 `0.1.0b3`。自动化测试只验证
协议状态机、异常路径和资源释放，不是仪表或接线的安全认证。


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
| 配置等待 | settle_seconds，默认 0.2 s | 打开所需输出并回读后、正式取数前等待；不是命令之间的统一间隔。 |
| I/O 超时 | io_timeout_seconds，默认 3.0 s | 每次通信的等待上限；Apply 会检查调用预算。 |
| 仪表参数 | nplc | 积分参数；与电网频率有关，不能直接当作软件 sleep。 |

行间关闭和序列结束关闭是两个独立开关，默认均开启。关闭任一开关后仍需回读确认输出；异常和 Disable 走关闭路径。run_end 的保留分支按设置及状态执行，不能把 Stop 一概画成无条件断电。

除明确标出的等待外，不假定驱动存在统一命令间隔；未增加 sleep 不表示 I/O 耗时为零。

<a id="sequence-a"></a>
### A：连接与配置

![A：连接与配置](docs/sequence-a.svg)

Apply 连接、识别、建立关闭基线并写入及回读设置。

- **A01 · Enable 与 Apply**：型号必须明确为 2400。重新 Apply 先关闭旧输出并释放旧会话；不发送 *RST。
- **A02 · 测量与源配置**：电流源与电压源分支互斥；图中缩写字段均属于 SOUR: 或 SENS:，完整构造见 keithley_2400.configuration_commands。
- **A03 · 积分与返回格式**：设置完成后依次回读源模式、源值、compliance、并发测量、功能列表、两路 NPLC、远端感测和数据列。
- **A04 · Apply 结束**：输出必须为 OFF、错误码为 0，才能将 desired_settings 提升为 applied_settings。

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

- **C01 · 取数前**：输出必须回读 ON；等完设定的建立时间后才读数。
- **C02 · 数据读取**：compliance 查询按源模式选其一，READ? 返回 VOLT,CURR；本取数路径不额外查询 SYST:ERR?。
- **C03 · 行边界与返回**：先完成输出状态确认，再返回当前槽位的一行；通信或安全状态错误终止序列。

<a id="sequence-d"></a>
### D：结束与关闭

![D：结束与关闭](docs/sequence-d.svg)

run_end 按配置确认；异常与 close 请求关闭。

- **D01 · run_end**：completed/stopped/error 均进入此事件；保留与否由 output_off_at_sequence_end 决定，不能跳过状态确认。
- **D02 · 异常与 Disable**：关闭未确认时报告 SAFE_STATE_UNCONFIRMED，不能把回收进程当作物理输出关闭。

### 代码与离线核对

协议与流程来源：[backend.py](backend.py)、[keithley_2400.py](keithley_2400.py)、[constants.py](constants.py)。

对应测试：[test_keithley_2400.py](../../tests/test_keithley_2400.py)。现有断言示例：

- `test_open_reads_registry_without_opening_transport`
- `test_apply_constant_current_four_wire_reads_back_and_stays_off`
- `test_output_can_remain_on_after_sequence_end_until_disable`
- `test_measurement_io_failure_that_cannot_safe_off_is_fatal`

2026-12-02，以本仓库 `main` 的 `1c69e3e` 和配套核心 `9748c93` 核对；module 仓库全套离线测试 **229 项通过**。这是全仓库的代码/假通讯验证结果，不是本型号的实机认证，也不是每条现场指令已验证的承诺。

<!-- sequence-guide:end -->

## 接线

2-wire 使用 `INPUT/OUTPUT HI` 与 `INPUT/OUTPUT LO`。4-wire 还必须把
`4-WIRE SENSE HI/LO` 接到 DUT 对应端。模块通过 `:SYST:RSEN OFF/ON` 选择两线或
四线；手册明确警告，4-wire 状态下断开 sense lead 可能使源端升高输出以补偿压降。

Model 2400 的绝对命令能力约为 ±210 V、±1.05 A，连续工作边界为 22 W。模块只验证
仪表合法命令范围，不提供未经真实样品验证的软件功率上限。实际接线、允许功耗、保险、
屏蔽和人员防护必须在仪表及实验流程中完成。

## 生命周期

- **Enable**：只读取核心已确认的 Measurement 资源表，不扫描 VISA、不连接、不 Apply、
  不打开输出。
- **Apply Settings**：连接并核对 `*IDN?`，先关闭输出，再写入并读回源模式、源值、
  compliance、NPLC 和 sense mode；固定启用 concurrent V/I measurement，并移除可能
  遗留的其他测量函数；结束时再次确认 `OUTP? = 0`。
- **Measure**：本模块没有声明 `slots`，所以核心在每个逻辑槽位都调用一次
  `measure(slot, api)`；确认设置未被前面板改变，打开输出，等待 settle，并读取
  电压/电流和 compliance。
- **Stop / Error / completed**：`run_end` 默认关闭并确认输出；取消 SEQ-end 选项时，
  保留上一条成功测量留下的输出状态。模块保持 Enabled 和连接状态。
- **Disable / 应用退出**：`close(api)` 关闭并确认输出后释放 VISA session。

任何无法确认输出已经关闭、设置读回不一致、通信中断或型号不匹配都属于框架 Error，
会中止 SEQ。单次读数超量程、compliance 或无法计算电阻属于数据 Warning，写入状态行并
继续后续 SEQ。

## DAT 列和状态码

每次逻辑槽位调用写一行。若同时启用了四槽位扫描模块，一条 `T Measure` 会调用 2400
四次，并把四次新读数分别写入 CH1-CH4 对应的四行；没有扫描模块时只调用一次。

Settings 中的 `Turn output off after each DAT row` 默认勾选：每行发送前确认输出 OFF，
采样后关闭并读回。取消勾选后，输出会在成功行之间以及 SEQ Pause 期间保持活动，以免
每个通道行反复开关；下一行仍重新采样。

`Output OFF at SEQ end` 也默认勾选。只有同时取消两个选项，成功测量留下的连续偏置才会
跨过 `completed`、Stop 或 Error 的 `run_end`，并在下一次 SEQ 开始时保持不间断。该选项
不会主动打开原本关闭的输出。Disable、重新 Apply、应用退出，以及 Measure 自身发生
通信/配置/取消异常时，仍会请求并确认输出 OFF。

DAT 列：

| 列 | 含义 |
| --- | --- |
| `Resistance` | `Voltage / Current`，单位 Ω |
| `Voltage` | 2400 返回的实际电压，单位 V |
| `Current` | 2400 返回的实际电流，单位 A |
| `StatusCode` | 非负整数数据状态 |

状态码：

- `0`：正常；
- `1`：仪表超量程哨兵值或非有限结果；
- `2`：当前源模式对应的 compliance 已触发；
- `3`：电流为零或返回格式无法形成有效电阻。

当 `StatusCode != 0` 时，`Resistance`、`Voltage`、`Current` 全部留空，避免异常读数被
误当成正式数据。数据问题同时以去重 Warning 报告；下一次正常读数会解除该 Warning。

## 外部依赖

PyVISA 由 OpenLab Control 主框架统一提供。Windows 仍需预先安装可用的 VISA
implementation（例如 NI-VISA 或 Keysight IO Libraries）；厂商驱动不是 Python wheel，
不能由模块离线依赖安装器代替。
