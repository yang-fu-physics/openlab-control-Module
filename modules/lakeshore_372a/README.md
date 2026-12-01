# Lake Shore 372A Measurement Module

This module controls one Model 372/372A measurement input scanner through a
VISA GPIB resource. It requires a locally installed VISA implementation such
as NI-VISA or Keysight VISA.


<!-- sequence-guide:start -->
<a id="sequence-guide"></a>
## 运行总图与指令分图

总图先定位 A—D 阶段，分图按当前代码列出指令、读回条件、等待和异常去向。图中的参数来自现场配置或本次 Apply；长指令换行只为排版，垂直距离不表示真实耗时。

![运行总图](docs/sequence-overview.svg)

| 入口 | 分图 | 重点 |
| --- | --- | --- |
| A | [连接与配置](#sequence-a) | 全部配置按 FILTER → INSET → INTYPE 写后核对 |
| B | [序列准备](#sequence-b) | Run 开始重新确认全部启用输入分流 |
| C | [单槽位扫描](#sequence-c) | 切换、两份即时快照和测量读数 |
| D | [分流与关闭](#sequence-d) | 全部启用通道独立尝试并汇总失败 |

### 时间与连接边界

| 类型 | 当前值或来源 | 检查含义 |
| --- | --- | --- |
| 配置等待 | pause_seconds，默认 3 s | 解除当前输入分流后等待，再取第一份即时温场快照。 |
| 配置等待 | filter_settle_seconds，默认 10 s | 两份温场快照之间等待；即使仪表滤波关闭也执行。 |
| 仪表参数 | FILTER / INSET 中的 settle/pause | 写入仪表配置，不再叠加额外 Scan Dwell。 |
| I/O 超时 | io_timeout_seconds，默认 3.0 s | 只对通信故障执行有界恢复；回包/配置/安全错误不靠重连掩盖。 |

四个逻辑槽位映射四个唯一物理输入，一次 measure 只处理当前启用槽位。分流而非虚构 Output OFF 是本模块的安全动作；关闭滤波不等于跳过温场平均窗口。

除明确标出的等待外，不假定驱动存在统一命令间隔；未增加 sleep 不表示 I/O 耗时为零。

<a id="sequence-a"></a>
### A：连接与配置

![A：连接与配置](docs/sequence-a.svg)

全部配置按 FILTER → INSET → INTYPE 写后核对。

- **A01 · Apply 前置**：只在完整 Apply 成功后记录 applied_settings。
- **A02 · 四个所选输入逐一配置**：分流位=1；Disabled 槽位仍显式禁用并分流，临时选择兼容量程不改保存值。多行展示的是一条命令的参数。

<a id="sequence-b"></a>
### B：序列准备

![B：序列准备](docs/sequence-b.svg)

Run 开始重新确认全部启用输入分流。

- **B01 · run_start**：Apply 到 Run 之间可有人改前面板，所以不能只沿用旧的分流结论。

<a id="sequence-c"></a>
### C：单槽位扫描

![C：单槽位扫描](docs/sequence-c.svg)

切换、两份即时快照和测量读数。

- **C01 · 当前输入事务**：先选通再解除分流；关闭仪表内部 autoscanning，由核心决定槽位次序。
- **C02 · 两份温场快照**：第二份时间戳必须更新；平均温度归一到 K、磁场归一到 Oe。
- **C03 · 读取当前物理输入**：依次读取 R、正交分量、功率、状态；相位为 atan2(Q,R)，按激励模式计算电流。
- **C04 · 分流与稀疏结果**：过量程/compliance 为 Warning；解析或计算失败还执行分流。分流未确认为 Error，不能把读数成功当作事务成功。

<a id="sequence-d"></a>
### D：分流与关闭

![D：分流与关闭](docs/sequence-d.svg)

全部启用通道独立尝试并汇总失败。

- **D01 · run_end**：一个通道失败仍尝试其余通道；任何未确认分流都使 Run 故障。
- **D02 · Disable / 部分初始化失败**：close 幂等；无连接时没有真实输出动作。

### 代码与离线核对

协议与流程来源：[backend.py](backend.py)、[lakeshore_372a.py](lakeshore_372a.py)、[constants.py](constants.py)。

对应测试：[test_lakeshore_372a.py](../../tests/test_lakeshore_372a.py)。现有断言示例：

- `test_open_reads_registry_but_does_not_connect_or_apply`
- `test_apply_measure_four_rows_and_shunt_each_channel`
- `test_system_snapshots_bracket_filter_settle`
- `test_disabled_channel_uses_safe_hardware_range_without_changing_saved_value`

2026-12-02，以本仓库 `main` 的 `1c69e3e` 和配套核心 `9748c93` 核对；module 仓库全套离线测试 **229 项通过**。这是全仓库的代码/假通讯验证结果，不是本型号的实机认证，也不是每条现场指令已验证的承诺。

<!-- sequence-guide:end -->

## Framework dependency status

PyVISA and typing_extensions are shared framework dependencies provided directly
by OpenLab Control and are not repeated in the module manifest. All modules use
the core's locked Python dependencies.

The VISA vendor implementation itself is a system driver, not a Python wheel.
Install and configure NI-VISA or Keysight VISA separately on the instrument
computer; that operation is outside OpenLab Control.

## Measurement order

The dynamic `slots` property returns the enabled R1-R4 logical slots.
After `on_event("run_start", ...)`, the core freezes those slots and invokes
this backend once for each current slot. When another scanner is enabled, R1 is
aligned with its CH1, R2 with CH2, and so on; each logical channel remains one
DAT row. For the current slot, the module:

1. enables/configures the selected physical input (1-16) while keeping its
   excitation shunted;
2. sends and verifies `SCAN <channel>,0`, then unshunts and verifies the
   selected input;
3. waits the configured change-pause time;
4. asks the OpenLab core for a fresh primary temperature/field snapshot;
5. waits the configured filter-settle time;
6. asks for a second fresh system snapshot and reads `RDGR?`, `QRDG?`,
   `RDGPWR?`, and `RDGST?`;
7. writes one row for that slot, with the other R/phase/current/status slots
   blank;
8. shunts excitation immediately by default, including Stop/Error paths.

Temperature is normalized to kelvin and field to oersted before averaging.
The ordinary OpenLab system columns still contain the live values at row-write
time; `TemperatureAverage(K)` and `FieldAverage(Oe)` contain the requested
two-snapshot averages.

The snapshot order is **Change Pause → first snapshot → Filter Settle → second
snapshot**. The configured Filter Settle duration is used for this measurement
window even when the instrument filter is disabled. There is no separate Scan
Dwell setting. The required autoscan dwell field in `INSET` uses the same Filter
Settle value without adding another wait. `INSET` also configures input enable,
Change Pause, curve and temperature coefficient. OpenLab selects channels itself
using `SCAN <channel>,0`, keeping instrument autoscanning off.

`PhaseN` is `atan2(QRDG, RDGR)` in degrees. In current mode, `CurrentN` is the
configured nominal excitation current. In voltage mode it is estimated from
the reported excitation power and the dissipative resistance.

The per-row `StatusCode` column contains integers only:

- `0`: normal;
- `1`: overrange from any non-compliance `RDGST?` bit;
- `2`: current-source compliance from the `CS OVL` bit;
- `3`: invalid/non-finite measurement reply or invalid current calculation.

If several conditions occur together, code 3 takes priority because the
measurement cannot be trusted; otherwise `CS OVL` takes priority over the
other `RDGST?` bits, so a mixed status is code 2 rather than code 1.

Over-range and over-compliance are recoverable module Warnings and therefore
do not stop the SEQ. Every nonzero status emits a sparse row containing the
temperature/field averages and `StatusCode`, but leaves that slot's
`R/Phase/Current` fields empty; all unmeasured slots are empty as well. A
malformed/non-finite reply or invalid current calculation additionally shunts
that input. The module raises a deduplicated Warning and continues with the
next slot while channel and safety state remain known. Exhausted GPIB retries,
an uncertain write, invalid settings readback, stale system snapshots, identity
mismatch, or unconfirmed shunt are system Errors and stop the SEQ.

Only transport errors (OS/VISA I/O failures) trigger bounded reconnection.
Invalid replies and driver exceptions are handled directly without reconnecting.
If identity verification fails after a genuine communication failure, retries
stop immediately and the identity error is reported directly.

## Safety and first hardware test

- Enable calls `open(api)` and reads the core's confirmed Measurement resource
  table only; it does not enumerate VISA, connect, or apply saved settings.
- Apply Settings verifies `*IDN?`, configures only the four selected physical
  inputs, reads every setting back, and leaves excitation shunted.
- Each scan switch and excitation-shunt change is read back before a value is
  accepted.
- At least one slot must be enabled and all four physical channel selections
  must be unique.
- The Settings page disables resistance ranges that Figure 1-16 marks
  unavailable for the selected current or voltage excitation. A user
  excitation change moves an incompatible old selection to the nearest
  available range. Loaded settings are preserved for review and never block
  Enable or Test Connection. Apply rejects an incompatible Enabled slot before
  opening the instrument; an incompatible Disabled slot is kept disabled and
  shunted with a temporary compatible instrument value without altering its
  saved setting.
- The estimated scan duration must fit inside the core module operation
  timeout.
- The `run_end` event for completed/Stop/Error shunts all enabled configured
  inputs. `close(api)` on Disable/application exit also releases VISA resources.

Before connecting a sample, verify the GPIB address and commands with the
instrument disconnected from sensitive sensors, then test the smallest safe
excitation and the physical emergency procedure. This software behavior is
not a substitute for hardware interlocks.

Implementation commands and status bits were checked against the uploaded
Lake Shore Model 372 AC Resistance Bridge and Temperature Controller manual,
Figure 1-16, section 2.5.5.1, and interface-command pages 162, 165-168, 172,
and 174-175. A real instrument has not yet been connected, so this module
remains beta hardware support.
