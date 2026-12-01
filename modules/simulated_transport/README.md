# Simulated Transport

无硬件的四槽位示例。`slots = 4`，因此核心调用 `measure(slot, api)` 四次，
分别写 R1–R4 四个稀疏行。

模块自定义 `StatusCode`：0 正常；1 表示模拟电阻超过 `warning_threshold_ohm`。状态 1
同时报告去重 Warning，并让当前 R 值留空。该语义属于本模块，不是核心统一规则。

<!-- sequence-guide:start -->
<a id="sequence-guide"></a>
## 运行总图与指令分图

总图先定位 A—D 阶段，分图按当前代码列出指令、读回条件、等待和异常去向。图中的参数来自现场配置或本次 Apply；长指令换行只为排版，垂直距离不表示真实耗时。

![运行总图](docs/sequence-overview.svg)

| 入口 | 分图 | 重点 |
| --- | --- | --- |
| A | [初始化与设置](#sequence-a) | 模拟连接和参数应用，不发物理命令 |
| B | [序列事件](#sequence-b) | 仅更新本地模拟输出与活动标记 |
| C | [四槽位模拟测量](#sequence-c) | 每次调用仅返回当前 Rn |
| D | [模拟收尾](#sequence-d) | 清除状态，没有实际硬件关断 |

### 时间与连接边界

| 类型 | 当前值或来源 | 检查含义 |
| --- | --- | --- |
| 固定模拟等待 | open()：0.08 s | 仅模拟连接延迟，不建立通信。 |
| 配置模拟等待 | delay_seconds，默认 0.1 s | 每槽位先等待，再取即时温场快照并计算。 |
| 通信 | 无 VISA / TCP 指令 | 没有物理 I/O 超时或硬件关闭命令。 |

本模块只演示框架生命周期、温场上下文和稀疏行；不能用其通过代替真实仪表协议验证。未 Apply 时测量代码使用 desired/default 设置，不能照搬真实源表的 Apply 拦截条件。

除明确标出的等待外，不假定驱动存在统一命令间隔；未增加 sleep 不表示 I/O 耗时为零。

<a id="sequence-a"></a>
### A：初始化与设置

![A：初始化与设置](docs/sequence-a.svg)

模拟连接和参数应用，不发物理命令。

- **A01 · open**：不扫描、不打开硬件会话。
- **A02 · configure**：没有硬件 Apply 或读回。

<a id="sequence-b"></a>
### B：序列事件

![B：序列事件](docs/sequence-b.svg)

仅更新本地模拟输出与活动标记。

- **B01 · run_start**：这两个标记是内存中的模拟状态。

<a id="sequence-c"></a>
### C：四槽位模拟测量

![C：四槽位模拟测量](docs/sequence-c.svg)

每次调用仅返回当前 Rn。

- **C01 · 模拟一行**：四个槽位由核心依次调度；不是一次调用循环返回四行。
- **C02 · 数据质量**：每行只有当前槽位测量列，其他槽位由核心留空。

<a id="sequence-d"></a>
### D：模拟收尾

![D：模拟收尾](docs/sequence-d.svg)

清除状态，没有实际硬件关断。

- **D01 · run_end**：completed/stopped/error 均清除本地输出标记。
- **D02 · close**：不发送任何硬件命令。

### 代码与离线核对

协议与流程来源：[backend.py](backend.py)。

对应测试：[test_simulated_transport.py](../../tests/test_simulated_transport.py)。现有断言示例：


2026-12-02，以本仓库 `main` 的 `1c69e3e` 和配套核心 `9748c93` 核对；module 仓库全套离线测试 **229 项通过**。这是全仓库的代码/假通讯验证结果，不是本型号的实机认证，也不是每条现场指令已验证的承诺。

<!-- sequence-guide:end -->
