# Keithley 6221 AC Current Source

独立 AC 源模块，适用于 OE1022D、SR830 等外参考锁相仪。模块只连接 6221；没有 SR830
驱动，也不应与 Delta 模块同时占用同一台 6221。Enable/载入不写仪表；Apply 校验身份并
确认关断，不开启激励。填写样品 RMS 电流上限、**最大步进电流**、**步进间隔**、电压
compliance、频率和物理接线对应的 Phase Marker 输出线。

```text
T Module Scan "keithley_6221_ac" "scan_current" {"point_mode":"Linear","start":"100u","stop":"500u","steps":5,"settle_seconds":3.0}
T     Measure
T End Scan
```

`Scan Current` 支持框架原生的 **Linear**、**Log** 和 **List** 三种模式（SEQ 中显式携带 `point_mode`），`Scan Current` 与 `Set Current` 参数窗口自动同步 Settings 中的样品电流上限（`max_current`）。

也可加入 `Scan Frequency`（保持 List 模式）。参数支持 Hz、mHz 和 kHz（例如 `137.77`、`1kHz`），
每点改变频率后等待，再执行子指令。如果已经设了非零电流，扫频保持该幅值和 Marker，
不关断或重新 ARM；如果输出本来是关的，就只更新后续扫流会使用的频率。要以固定
电流扫频，先执行 `Set Current`，再放 `Scan Frequency` 和 `Measure`；原来的单点 `Scan Current` 写法也保留。
扫频上限还要考虑读数仪表的参考和谐波范围，例如 OE1022D 的 (2f) 不得超过 102 kHz。

定电流扫温／扫场时，先执行 **Set Current**，再执行温度／磁场扫描。
电流支持 A、mA、µA 等输入（如 `1mA`），是 RMS 值；使用同一套上限校验、固定量程、
平滑升降流和写后回读逻辑。等待设定的稳定时间后进入下一条指令，后续 `Measure` 不改电流。
例如先设 1 mA，再执行界面中的 Scan Temperature：

```text
T Module Command "keithley_6221_ac" "set_current" {"current":"1mA","settle_seconds":3.0}
```

`Set Current = 0` 会先降幅再关闭输出。未显式设零时，电流保持到下一次 Set／Scan Current
或 SEQ 收尾；Stop、结束、错误、操作取消和 Disable 均先尝试降幅，再关闭输出。

- 首个非零点以最小正弦幅值启动。接下来保持输出和固定量程，只逐级改变幅值；
  软件相邻设定点之差不超过配置的步进，达到测量点后再等 SEQ 参数里的稳定时间。
- 负点只将共同参考 Marker 切至 180°，不是实际波形的反相。跨符号先降到最小幅值，
  切 Marker 再升；不会在大电流处直接切相位。明确扫描到零时，降到最小幅值再关闭，
  因此零点没有来自 6221 的参考脉冲。
- 正常结束、Stop、错误、操作取消和 Disable 统一先读取实际输出幅值，再按配置步长和间隔
  降至固定量程的最小幅值，随后关断并读回确认。收尾降流不再响应 Pause／Stop，避免重复
  取消打断降流；关闭运行窗口会等待收尾完成。若剩余操作或关闭超时不足以走完所有降流步
  （例如 `Disable` 的短关闭超时），会提前结束降流并优先确认关闭输出，同时给出 Warning。
  通信或回读故障导致无法继续降流时，仍尝试关闭并报告错误；无法确认关闭会明确报错。不会重新 ARM 或重启失效波形。
- `Measure` 不重新设置电流，只读回源状态，记录带符号的 RMS 设定、仪表读回的 RMS
  幅值、频率、Marker 和 compliance。V/I 留给后处理。

依据 [6221 Reference Manual，第 7 章波形命令](https://download.tek.com/manual/622x-901-01%28B-Jun2005%29%28Ref%29.pdf#page=233)。
SCPI 命令和范围也对照了 [PyMeasure 的 6221 驱动](https://github.com/pymeasure/pymeasure/blob/master/pymeasure/instruments/keithley/keithley6221.py)，
没有新增 PyMeasure 运行时依赖。
当前只通过模拟测试：软件不在非零点之间发送关闭或重启命令，不等于已验证仪表输出无瞬态。
**首次请先接耐受已知的假负载，用示波器确认调幅过程和零点关断，再接样品。**

<!-- sequence-guide:start -->
<a id="sequence-guide"></a>
## 运行总图与指令分图

总图先定位 A—D 阶段，分图按当前代码列出指令、读回条件、等待和异常去向。图中的参数来自现场配置或本次 Apply；长指令换行只为排版，垂直距离不表示真实耗时。

![运行总图](docs/sequence-overview.svg)

| 入口 | 分图 | 重点 |
| --- | --- | --- |
| A | [连接与配置](#sequence-a) | Apply 仅识别并确认源输出关闭 |
| B | [序列与源扫描](#sequence-b) | 启动确认、波形建立、斜坡和频率更新 |
| C | [状态测量](#sequence-c) | 读取当前源状态，不增加电阻测量 |
| D | [降幅与关闭](#sequence-d) | run_end、异常与 Disable 的预算内关断 |

### 时间与连接边界

| 类型 | 当前值或来源 | 检查含义 |
| --- | --- | --- |
| 配置等待 | ramp_interval，默认 0.2 s | 每个幅度步进之前等待；至少 0.1 s。 |
| 配置等待 | SEQ settle_seconds，默认 3.0 s | 完成电流/频率更新后等待。 |
| I/O 超时 | io_timeout，默认 0.5 s | 仅允许 0.1–1.0 s，并为收尾预留预算。 |
| 关闭预算 | 3×I/O timeout + 0.4 s | 收尾优先完成最终关断，预算不足时允许缩短降幅并 Warning。 |

此模块不拥有锁相仪连接。负电流以 Phase Marker 180° 表示，波形幅值始终为非负 RMS；测量返回源状态，不测电阻。正常降幅用协作等待，Stop 后收尾降幅使用有界普通 sleep，避免再次取消收尾。

除明确标出的等待外，不假定驱动存在统一命令间隔；未增加 sleep 不表示 I/O 耗时为零。

<a id="sequence-a"></a>
### A：连接与配置

![A：连接与配置](docs/sequence-a.svg)

Apply 仅识别并确认源输出关闭。

- **A01 · Enable / Apply**：Enable 不写仪表；身份必须为 6221。
- **A02 · 安全初态**：Apply 保存设置但不启动波形；完整波形配置在第一个非零电流指令中执行。

<a id="sequence-b"></a>
### B：序列与源扫描

![B：序列与源扫描](docs/sequence-b.svg)

启动确认、波形建立、斜坡和频率更新。

- **B01 · run_start**：本阶段不打开输出。
- **B02 · 首个非零电流点**：每项均带 SOUR:WAVE: 前缀。这里没有 Delta 模式的固定 3 秒 ARM 等待，不能照搬 Delta 图。
- **B03 · 电流 / 频率点更新**：新频率在原幅度下更新，不随意 Abort。扫描前按步数和 I/O 上限验证总预算。

<a id="sequence-c"></a>
### C：状态测量

![C：状态测量](docs/sequence-c.svg)

读取当前源状态，不增加电阻测量。

- **C01 · measure**：依次确认幅度、相位标记、频率；B3 为 compliance。零点输出 OFF 时不查询其余波形状态。
- **C02 · 返回源数据**：返回的电流是指令值与回读一致后采用的值；本模块不发送 OE1022D 指令。

<a id="sequence-d"></a>
### D：降幅与关闭

![D：降幅与关闭](docs/sequence-d.svg)

run_end、异常与 Disable 的预算内关断。

- **D01 · 尝试平缓下降**：AMPL 均指 SOUR:WAVE:AMPL。收尾预算不足时截短斜坡，最终关闭仍在 finally 中请求。
- **D02 · 最终关闭**：输出不能确认关闭则 Error；斜坡被缩短但关断已确认时报告截短 Warning。
- **D03 · Disable / 退出**：run_end 保持模块 Enabled；close 还清除设置、频率和连接身份。

### 代码与离线核对

协议与流程来源：[backend.py](backend.py)、[keithley_6221.py](keithley_6221.py)。

对应测试：[test_oe1022d_lockin.py](../../tests/test_oe1022d_lockin.py)。现有断言示例：

- `test_failed_and_cancelled_source_operations_go_safe`

2026-12-02，以本仓库 `main` 的 `1c69e3e` 和配套核心 `9748c93` 核对；module 仓库全套离线测试 **229 项通过**。这是全仓库的代码/假通讯验证结果，不是本型号的实机认证，也不是每条现场指令已验证的承诺。

<!-- sequence-guide:end -->
