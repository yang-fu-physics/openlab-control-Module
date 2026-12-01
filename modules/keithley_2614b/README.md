# Keithley 2614B Dual-Channel Resistance

这是面向 **Keithley Model 2614B** 两个独立 SMU 通道（SMU A / SMU B）的 Beta
Measurement Module。每个通道可独立选择：

- 恒流源，读取电压和电流，计算 `R = V / I`；
- 恒压源，读取电压和电流，计算 `R = V / I`；
- 2-wire local sense 或 4-wire remote sense；
- 独立 source level、compliance 和 NPLC。

尚未用真实 2614B、GPIB 控制器、双通道接线和联锁测试夹具验证，因此版本保持
`0.1.0b3`。自动化测试验证 TSP 状态机和异常清理，不是硬件安全认证。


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
| I/O 超时 | io_timeout_seconds，默认 2.0 s | 每次通信的等待上限；Apply 会检查调用预算。 |
| 仪表参数 | nplc | 积分参数；与电网频率有关，不能直接当作软件 sleep。 |

行间关闭和序列结束关闭是两个独立开关，默认均开启。关闭任一开关后仍需回读确认输出；异常和 Disable 走关闭路径。run_end 的保留分支按设置及状态执行，不能把 Stop 一概画成无条件断电。 两个 SMU 共用一个 worker 和会话；measure() 同时偏置启用通道，按 A→B 取数并合为一行，不把 A/B 展开成两个逻辑槽位。

除明确标出的等待外，不假定驱动存在统一命令间隔；未增加 sleep 不表示 I/O 耗时为零。

<a id="sequence-a"></a>
### A：连接与配置

![A：连接与配置](docs/sequence-a.svg)

Apply 连接、识别、建立关闭基线并写入及回读设置。

- **A01 · 两通道基线**：s 分别代入 smua、smub。两通道都要关闭；HIGH_Z 也分别验证。
- **A02 · 每个启用通道的 TSP 配置**：上述字段均以 s. 为前缀，枚举值也使用 s.；真实逐条 TSP 字符串见 configuration_commands。
- **A03 · 逐项核对**：只有所有启用通道通过设置回读，才接受本次 Apply。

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

- **C01 · 双通道取数前**：保持分支允许已验证的偏置继续；打开顺序 A→B，任何一步失败都请求双通道关闭。
- **C02 · 依次 A→B 读取**：两行是同一条 TSP 查询的换行展示；分别返回 V、I、compliance，A/B 并非原子同时采样。
- **C03 · 输出与一行数据**：数据质量 Warning 不伪装成框架 Error；关闭未确认则不能按成功行继续。

<a id="sequence-d"></a>
### D：结束与关闭

![D：结束与关闭](docs/sequence-d.svg)

run_end 按配置确认；异常与 close 请求关闭。

- **D01 · 分别关闭 A/B**：一路失败仍尝试另一路，汇总失败；不能用单路关闭代替整台源表安全态。
- **D02 · run_end 保留分支**：默认执行 D01；保留选项关闭时只在核对通过后维持偏置，异常则请求双路关闭。
- **D03 · close / 异常**：释放会话不等于硬件已经关断，未确认状态按错误报告。

### 代码与离线核对

协议与流程来源：[backend.py](backend.py)、[keithley_2614b.py](keithley_2614b.py)、[constants.py](constants.py)。

对应测试：[test_keithley_2614b.py](../../tests/test_keithley_2614b.py)。现有断言示例：

- `test_open_reads_registry_without_opening_or_writing`
- `test_apply_configures_two_independent_channels_and_high_z_off`
- `test_outputs_can_remain_on_after_sequence_end_until_disable`
- `test_second_channel_output_readback_failure_aborts_without_rows`

2026-12-02，以本仓库 `main` 的 `1c69e3e` 和配套核心 `9748c93` 核对；module 仓库全套离线测试 **229 项通过**。这是全仓库的代码/假通讯验证结果，不是本型号的实机认证，也不是每条现场指令已验证的承诺。

<!-- sequence-guide:end -->

## 测量顺序

本模块没有声明 `slots`。每个逻辑槽位调用都会一次完成全部 Enabled
SMU 通道并写一个宽表行；A/B 不是核心用来对齐其他扫描模块的逻辑槽位。
若同时启用了四槽位扫描模块，一条 `T Measure` 会调用 2614B 四次，每次都重新读取
Enabled 的 A/B；没有扫描模块时只调用一次。

每次调用按以下顺序执行：

1. 确认 A/B 输出均为 OFF，Enabled 通道配置与读回一致；
2. 依次打开 Enabled 通道，因此 settle 阶段所有 Enabled DUT 同时保持偏置；
3. 共同等待一次 `settle_seconds`；
4. 按 A、B 顺序分别读取 V、I 和 `source.compliance`；
5. 关闭 A/B 并逐个读回确认 OFF；
6. 将 A/B 结果合在当前逻辑槽位的一个宽表行中；Disabled 通道的整组列留空。

读取 V 和 I 使用同一条 TSP 请求中的连续测量函数。两个 DUT 在读取期间都保持偏置，
但 A/B 的 ADC 转换并非严格同时发生。

## 输出边界与联锁

2614B 用户手册给出的能力包括约 ±202 V、±1.515 A、每通道 30.603 W。模块按手册
maximum limits 检查组合：

- 源电流绝对值超过 100 mA 时，voltage limit 不得超过 20 V；
- 源电压绝对值超过 20 V 时，current limit 不得超过 100 mA；
- 其他设置仍不能超过仪表绝对命令范围。

200 V source range 只有物理 interlock 有效时才能打开。模块没有联锁绕过设置，也不会
模拟联锁信号；若输出读回不是 ON，Measure 立即 Error 并关闭两个通道。危险电压必须
使用额定接线、安全屏蔽、接地和闭合的联锁测试夹具。

模块不另加未经真实样品验证的软件安全上限。这里的 current/voltage limit 是 2614B
硬件 compliance，真实样品允许的边界仍需操作员在实验流程中确定。

## 生命周期

- **Enable**：只读取核心已确认的 Measurement 资源表，不扫描 VISA、不连接。
- **Apply Settings**：连接并验证型号，先关闭 A/B，设置 `OUTPUT_HIGH_Z`，再配置和
  读回两个 Enabled 通道；结束保持全部输出 OFF。
- **Measure**：默认只在采样事务内输出；取消逐行关闭选项时可跨成功行保持 Enabled
  输出。Stop、通信异常或任一通道失败会直接请求 A/B OFF。
- **completed / stopped / error**：`run_end` 默认严格读回 A/B 都是 OFF；取消 SEQ-end
  选项时保留上一条成功测量留下的 Enabled 输出。连接保持。
- **Disable / 退出**：`close(api)` 确认 A/B OFF 后关闭 VISA session。

Settings 中的 `Turn SMU A/B outputs off after each DAT row` 默认勾选。取消勾选后，
Enabled 输出会在成功行之间以及 SEQ Pause 期间保持活动；每个逻辑槽位仍重新读取 A/B。

`Output OFF at SEQ end` 也默认勾选。只有同时取消两个选项，成功测量留下的连续偏置才会
跨过 `completed`、Stop 或 Error 的 `run_end`，并在下一次 SEQ 开始时保持不间断。该选项
不会主动打开原本关闭的输出，也不允许 Disabled 通道保持输出。Disable、重新 Apply、
应用退出，以及 Measure 自身发生通信、配置或取消异常时，仍会请求并确认 A/B 输出 OFF。

## DAT 列和状态码

一个 DAT 行包含两组固定列：

| SMU A | SMU B |
| --- | --- |
| `R1`, `Voltage1`, `Current1`, `StatusCode1` | `R2`, `Voltage2`, `Current2`, `StatusCode2` |

Disabled 通道的四列全部为空。Enabled 通道的状态码分别定义如下：

- `0`：正常；
- `1`：非有限、仪表哨兵或计算 overrange；
- `2`：该通道 `source.compliance` 为 true；
- `3`：电流为零或响应不能形成有效电阻。

`StatusCode1/2 != 0` 时只保留该通道的状态码；对应 `R`、`Voltage`、`Current` 留空。
一个通道的数据异常只产生去重 Warning，不中止另一个通道或 SEQ；通信、配置、输出与
安全状态异常属于 Error。

## 外部依赖

PyVISA 由 OpenLab Control 主框架统一提供。Windows 仍需预先安装 NI-VISA、Keysight
IO Libraries 等 VISA implementation；厂商驱动不是可由模块安装器代替的 Python wheel。
