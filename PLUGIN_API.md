# PCS 进程插件开发契约 v2

适用版本 **PCS 0.1.1-alpha**。插件可在自己的进程中使用模型、驱动和规划器。PCS 保留注意力分配、记忆形成、披露和行动签发权。每个实例的默认场域、进程和代次独立。通信扩展由宿主按授权端点额外隔离外部场域。

[安装与热插拔](README.md) · [Python 传感器](examples/sensor.py) · [Python 离散工具](examples/counter.py) · [Node 持续控制器](examples/pulse.mjs) · [静态 Rust 插件](#静态-rust-插件)

## 可选通信扩展

清单可加 `"features":["interaction.v1","endpoint.v1","media.v1","native.v1"]` 中需要的子集。未知、重复或未声明的授权均拒绝。安装不授权。每次 enable 或 rollback 须显式重复 `--feature 名称`，reload 保留已有授权。未声明或无授权的 v2 包保留原有传输。新包需要支持扩展的管理器与宿主，旧宿主不识别新增清单字段。插件在激活时核对必需能力，缺失则拒绝提供相应功能。Python 仅更新消息编解码表，现有高层 Python API 不提供端口处理器。

- 激活字段 `Activate.features = 10` 只传获准项。双向数据帧 `Envelope.port = 20` 由 channel、uint64 id、UTF-8 JSON 对象（1 至 65536 字节）及原始 data 组成，整帧仍受 1 MiB 限制。控制通道禁止 Port。非零 id 由宿主发起，插件原通道原编号应答，0 表示单向事件。它与快照、观察的请求编号相互独立。
- `interaction.v1` 供受权管理会话传递交互状态，`endpoint.v1` 供通信端点收发目录、权限和执行回执，`media.v1` 供已绑定会话交换二进制数据。宿主定义各通道消息与会话权限。它们和离散动作的 `flow`、`--share` 独立，不自动获得跨实例访问权。不得把原始媒体、凭据和登录码作为感知、用量或日志发送。
- Rust 在 `activate` 时用 `ctx.ports.subscribe()` 获取有界广播接收器，启动后 `recv().await` 获取 `Port`，以 `try_send` 回传。订阅者落后必须丢弃不完整状态。Node 处理器 `port(ctx,{ channel,id,json,data })` 中 id 为 bigint，data 为 Uint8Array。对非零 id 返回 `{ json, data? }`，由 SDK 写入响应编号。最多并发处理 32 帧且总载荷不超过 2 MiB，超限断开。对时序敏感的业务请在插件内串行化或按会话编号检查。发送背压由调用者处理。入队成功不代表设备已消费。
- `native.v1` 只支持 Node，不能作为 channel。必须同时提供 `--native-root 本机绝对目录`。宿主按实例提供互不包含的 `PCS_NATIVE_ROOT` 与 `PCS_PRIVATE_ROOT`。前者放受信任的本机组件，后者保存实例私有运行数据。Node 使用 `ctx.native.resolve(relativeFile)` 查找目录内普通文件，`ctx.native.load(relativeAddon)` 加载 .node。拒绝绝对路径、穿越和符号链接。管理器和 SDK 不会下载组件，也不证明其签名、ABI 或兼容性。原生代码获得进程级权限，只对经过独立验证的组件授予此权限。禁止把可写数据目录作为组件搜索路径。

### 仅授权账号交互

在支持此模式的管理器和宿主上，清单或实例可使用 `observe: false`、`actions: []` 和 `features: ["interaction.v1"]`。已有多功能插件也可仅授权 `--feature interaction.v1`。该模式允许 Node 另行声明和授予 `native.v1`，不可增加 `endpoint.v1` 或 `media.v1`。存储仍须独立声明和授权。旧管理器与宿主会拒绝此组合，IPC 消息格式不变。

Node 的 `activate` 初始化实例，`Start` 后 `port` 可接收管理请求。无感知授权时不调用 Node 的 `sense`。远程扫码时，插件经 `interaction.v1` 应答返回图片字节，展示由宿主控制台负责。SDK 不缓存图片。若来源只提供一次图片，插件须按代次和会话限时保存在内存，扫描、换码、过期、取消或停止后清除。轮询不可阻塞取消，迟到结果不得恢复旧图或旧会话。交互状态、图片格式和资源上限由对接宿主规定。

## 开发入口

Rust 插件单独建 Cargo 工作区。测试包提供 `plugin-kit/rust/pcs-plugin-{sdk,ipc,protocol}`，SDK 源码树中对应 `crates/` 下的三个目录。只依赖 `pcs-plugin-sdk`，保留相邻 IPC 与协议目录供 Cargo 解析。Rust 类型和 Python、Node 的消息表已生成。插件开发无需安装 protoc，无需链接 PCS 内核。

示例工程放在测试包的 `my-plugin/` 下，使用独立的 `Cargo.toml`。

```toml
[package]
name = "local-read"
version = "0.1.0"
edition = "2021"

[workspace]

[dependencies]
pcs-plugin-sdk = { path = "../plugin-kit/rust/pcs-plugin-sdk" }
tokio = { version = "1", features = ["macros", "rt"] }
serde_json = "1"
```

`src/main.rs` 实现一个无参离散动作。清单使用 `runtime = native`、动作名 `read`，`continuous` 填 `false`。

```rust
use pcs_plugin_sdk::{ActionHandler, ActionResult, ActionSession, Result, Runtime};

struct LocalRead;

impl ActionHandler for LocalRead {
    async fn handle(&self, task: ActionSession) -> Result<ActionResult> {
        if task.action != "read" || task.continuous || !task.check() {
            return Err("inactive or unexpected action".into());
        }
        Ok(serde_json::json!({"ready": true}))
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    Runtime::run(LocalRead).await
}
```

把下列内容存为 `my-plugin/manifest.json`。这里不申请感知、存储、投影、共享通道或其他实例的资源。

```json
{
  "api": 2, "id": "local-read", "version": "0.1.0", "runtime": "native",
  "observe": false, "state_schema": null,
  "actions": [{
    "name": "read", "description": "读取当前插件的就绪状态", "continuous": false,
    "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": false}
  }]
}
```

以下示例在解压后的 Windows 包中使用 PowerShell 7.3+、Python 3.10+ 和 Rust 1.96.0。从 `my-plugin` 目录执行，依赖已缓存时可以给 Cargo 命令加 `--offline`。首次生成的 `Cargo.lock` 应随插件项目提交。Cargo 会在部分文件系统上把产物硬链接到 `deps`，管理器只接受没有其他链接的普通文件，因此先复制到新目录再打包。不要放宽源文件检查。

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
if (!(Test-Path -LiteralPath .\Cargo.lock)) { cargo generate-lockfile }
cargo build --locked --target-dir .\target
$stage = New-Item -ItemType Directory -Path (Join-Path $env:TEMP "local-read-$([guid]::NewGuid())")
Copy-Item -LiteralPath .\target\debug\local-read.exe -Destination $stage.FullName
$manager = '..\plugin-kit\pcs_plugin.py'
$package = Join-Path $stage.FullName 'local-read.pcsp'
python -B $manager pack .\manifest.json (Join-Path $stage.FullName 'local-read.exe') $package
python -B $manager inspect $package
```

仅在确认自己刚构建的本地示例可信、已按[上手指南](README.md)启动全新测试实例后，继续在同一窗口执行。第三方包须使用独立可信来源的摘要。安装时不运行代码，启用才允许宿主启动进程。

```powershell
$cfg = '..\instance\config'
$digest = (Get-FileHash -Algorithm SHA256 -LiteralPath $package).Hash.ToLowerInvariant()
python -B $manager --config $cfg install $package --sha256 $digest
python -B $manager --config $cfg enable example --sha256 $digest --trust-code --arena private --action read
python -B $manager --config $cfg list
```

确认运行态为 `active` 后，私域动作目录会出现 `ext.example.read/<当前代次>`。规划只可选择完整的当前标识，动作名、无代次的名称或旧代次都不能执行。离线替身不保证选中它。宿主签发后，插件收到的局部动作名为 `read`，结果 `{"ready":true}` 是不可信工具数据。用 `python -B $manager --config $cfg disable example` 停用实例。

需要感知或生命周期时改为实现 `Plugin`。`activate(PluginContext)` 初始化，仅可用获准的快照。`sense(PluginContext)` 在目录生效后启动。`execute(ActionSession)` 处理单个签发动作。`stop()` 清理资源，也要容忍部分初始化。异步回调必须及时让出执行线程，局部队列需限长。私有配置从 `ctx.settings` 取得，遵守 `ctx.offline`。日志不能包含密钥、握手令牌或非公开数据。

## 声明式实例设置

v2 包可选填成对的 `settings_schema` 和 `ui_schema`，无需变更线协议。未声明两项的旧版 v2 包仍可运行，实例列表中的 `configurable` 为 `false`。管理器继续负责安装、授权、运行时和资源映射。控制面只编辑已经获准的实例设置。开发时可直接运行 `plugin-kit/examples/counter.json` 对应的 Python 示例，或参考独立工程 `plugins/live-voice/manifest.json` 的两页设置。

以下字段可以加入已有 v2 清单。模型和供应商字段只保存已发布目录中的标识，插件需自行实现对标识的解释，不能借此向 PCS 请求推理。

```json
{
  "settings_schema": {
    "type": "object", "required": ["provider", "candidates"],
    "properties": {
      "provider": {"type":"string"},
      "candidates": {"type":"array"},
      "advanced": {"type":"boolean","default":false},
      "sampling": {"type":"object","default":{"temperature":0.4}}
    }
  },
  "ui_schema": {
    "pages": [{
      "id":"routing", "title":"模型与采样",
      "groups":[{"title":"候选链","fields":[
        {"key":"provider","label":"供应商","widget":"provider-picker","source":"pcs"},
        {"key":"candidates","label":"候选模型","widget":"route-editor","provider_field":"provider"},
        {"key":"advanced","label":"自定义参数","widget":"switch"},
        {"key":"sampling","label":"采样","widget":"generation-parameters","visible_if":{"field":"advanced","equals":true}}
      ]}]
    }]
  }
}
```

表单为扁平对象，最多 64 个属性、16 个页面。每个属性在分组内恰好出现一次，页和字段使用短标识。属性可声明 `enum`、`minimum`、`maximum`、`maxLength`、`default`，不支持可执行代码和任意 JSON Schema。字段可加 `help`。条件 `visible_if` 以 `field` 指向先出现的非敏感标量字段，并给出 `equals` 或 `in` 之一。只校验可见必填项。切换条件后不再适用的设置会列入变更并在确认保存时移除。未声明的 CLI 专用字段不展示也不被覆盖。

| widget | 值和校验 |
|---|---|
| text、number、switch、select | string、integer 或 number、boolean、带 enum 的 string |
| provider-picker、model-picker | 供应商或模型 ID。可选 `source` 为 `pcs`（默认）或 `private`。模型的 `provider_field` 可指向先出现且同来源的供应商 |
| route-editor | 有序模型 ID 数组，支持同样的来源和供应商约束 |
| generation-parameters | 仅接受 temperature（0 至 2）、top_p（0 至 1）、presence_penalty 和 frequency_penalty（−2 至 2）、max_tokens 或 max_output_tokens（1 至 1048576）、32 位整数 seed、reasoning_effort（none、minimal、low、medium、high、xhigh）。具体模型能力仍由插件检查 |
| modality-selector | 字符串数组，enum 声明可选项。所有数组限 32 项且不重复 |
| voice-picker、pricing-profile | 字符串，enum 声明音色或插件认可的费率档案 ID。选择档案本身不改变 PCS 账本 |
| credential、media-resource | 仅声明 `{"type":"string"}`。网页使用上传返回的引用，插件启动时收到该引用对应的本机绝对路径。禁止在清单、表单默认值和日志内放置明文密钥 |

私有目录填在 `ui_schema.catalog`，含 `providers:[{id,label,simulated?}]` 和 `models:[{id,label,provider,kind}]`。控制面通过 `catalog.private` 返回它。引用 PCS 已发布目录的草稿同时受目录版本校验。选择供应商或模型时不会复制密钥、请求头、端点或推理权限。插件仍按原 v2 `Activate.settings_json` 读取配置，设置本身不触发模型调用。声明 `usage_unit:"audio_ms"` 才能按音频毫秒解释用量自报。对于唯一私有供应商选择器且该供应商只有一个模型的情况，宿主可据其归属自报，并识别 `simulated:true` 的回放。自报永远不能证明平台扣款。

### 已发布目录的变更

PCS 模型与供应商在控制面发布前会检查当前已授权包中可见的 PCS 选择器和有序候选。通过 `POST /api/v1/config/validate` 查看 `plugin_impacts`。同 ID 变更经确认后把 `plugin_confirmation` 随原版本提交。改名或删除使引用失效时先重绑或停用，再验证。发布时使用与插件管理器相同的锁复核，过期返回 409。监督器只撤换受影响的代次。外部文件编辑没有网页预览，启动时仍会拒绝失效引用。私有目录不参与这一流程。完整的控制面契约见 PCS 主程序附带的 `CONTROL_API.md`，独立套件不含宿主接口文档。

### 调用顺序和敏感数据

1. 经委托人鉴权后，查询 `GET /api/v1/plugins/instances`，按 `instance` 读取 `GET /api/v1/plugins/instances/{instance}/settings`。保留不透明 `revision`。不要把当前目录安装状态从动作列表反推出来。
2. 需要时，向实例下的 `POST /credentials` 提交 `{revision,field,value}`，密钥仅接受 1 至 4096 字节可见 ASCII。向 `POST /resources` 提交 `{revision,field,media_type:"audio/pcm",data_base64}`，音频为 16 kHz 单声道 PCM16LE，最多 10 MiB，裸数据不能从内容核实采样率。上传响应只有 `{configured:true,reference}`，把引用填入草稿。已授权的 CLI 文件路径显示为 `operator-managed`，可原样保留。网页不能自选路径。更换语音服务商时必须重新提供专用密钥。
3. 向 `POST /settings/validate` 发送 `{revision,settings}`，提交完整可编辑设置，查看 `valid,errors,changes,requires_confirmation`。确认后向 `PUT /settings` 发送 `{revision,settings,confirm:true}`。发生 409 时重读并复核，切勿自动覆盖。宿主与 CLI 共用管理锁，保存时复核原始授权并原子替换，只有变更实例换代。
4. 保存返回 `pending` 仅表明期望态已落盘。继续读取实例设置，校对修订和新代次。其他状态包括 `starting`、`active` 和 `failed`。失效的旧操作不自动重试。旧包回退需重新授权，受管凭据不会随包迁移。

受管上传位于配置根的 `extensions-private.d`。引用按包摘要、实例、场域、字段名及控件类型隔离。宿主使用 Windows 当前用户专属目录 ACL 或 Unix 0700 目录，文件内容未额外加密。目录上限 256 MiB、512 个文件。后续上传时可回收超过 24 小时且已无引用的文件。迁移或分发时排除此目录及授权文件。进程没有操作系统沙箱，请只信任经审查的代码。

## 五类交互

| 原语 | 调用方式 | 宿主语义 |
|---|---|---|
| Observe | `ctx.observer.observe(Observation::text(...))` 或 `session.observe(Observation::uncertainty(...))` | 返回已路由序号。后者关联当前活动并提示不确定性，PCS 可以保持沉默 |
| Dispatch | 宿主调用 `execute` 或 `handle` | 动作、参数、场域、完整性、资源和代次经过核验。每实例同时至多一个任务 |
| Project | `session.context()` 取初值，`session.changed().await` 等最新视图 | 只推送当前任务允许知道的内容。版本递增，合并更新，空字段表示没有可用内容 |
| Report | `session.report(Effect { ... })`、`session.usage(units)`、函数返回值 | 两类进度均为插件自报。用量单独记录。技术回执不能证明外部对象接受或目标完成 |
| Revise / Revoke | `session.boundary(committed, blocked).await`、`session.cancelled().await` | 意图在自然边界修订。效果开始前逐次执行本地 `session.check()`，撤销时清空缓存并停止输出 |

观察由宿主赋号并绑定场域、来源、时间和密级。无委托人锚点，完整性固定为 `UntrustedExternal`。外部动作要求 `PrincipalVerified`，持续输入不会获得会话发起人的权限。工具返回沿用接收域保密级并标为外部不可信。清单描述不作可信指令，行动目录由宿主生成描述。没有直连模型、指定前额叶推理、工作空间广播、原始记忆读写、替其他任务执行或提交目标完成证据的 API。即使跳过 SDK，宿主仍会核验协议、权限和状态。

### 上下文与交付

- 持续任务自带当前意图。`--project` 可重复授权 `style`、`mood`、`goals`、`memories`、`decisions`。前两项分别给出表达风格和定性心智描述。目标限同场域且与当前动作相关，最多三项。没有原始驱力向量。
- 记忆与表达参考需要当前活动关联的观察序号。宿主只复用已发生的认知结果，不按插件的编号应答查询。记忆还须同场域、可流向接收域、`Shareable` 且为 `Native` 放行，最多两条。表达参考保留外部观察的低可信性质。视图不得跨任务、场域或代次缓存。
- `Report` 绑定代次、任务、修订、递增序号、半开区间 `[start, end)`、证据类别、可选文本和估算标记。`Generated` 和 `Executed` 各自从零连续推进，文本最多 4096 字节。最近一份完全相同的报告可幂等重送。旧修订只允许补报受限前缀。插件自报不进入受信的自身发言历史，模拟播放也不能证明真人听到。
- 离散动作修订为 0，持续动作从 1 开始。`committed` 表示已完成前缀，不得回退。等待边界、`Blocked`、`Yielding`、过期或失联均禁止新增效果。阻塞只报告状态变化。`Yielding` 可返回已有前缀的结案回执，宿主只采信已提交的边界量。高频帧留在插件本地，按语义变化上报。

## 全双工参考插件

参考实现位于源码树 `plugins/live-voice/`。清单关键字段如下，实际打包使用该目录的 `manifest.json`。

```json
{
  "api": 2, "id": "live-voice", "version": "0.1.1-alpha", "runtime": "native",
  "observe": true, "state_schema": null,
  "actions": [{
    "name": "converse", "description": "使用授权的回放流进行持续语音对话。",
    "continuous": true, "resource": "speech",
    "parameters": {"type":"object","properties":{},"required":[],"additionalProperties":false}
  }]
}
```

在新测试包根目录先启动一次 `Start.cmd` 创建实例。下列命令仅用于已核验完整发行包的本地示例。外部包需经可信独立渠道核对发布者和摘要。

```powershell
$cli = ".\plugin-kit\pcs_plugin.py"
$cfg = ".\instance\config"
$pkg = ".\plugin-kit\live-voice.pcsp"
$sha = (Get-FileHash -Algorithm SHA256 $pkg).Hash.ToLowerInvariant()
python -B $cli --config $cfg install $pkg --sha256 $sha
python -B $cli --config $cfg enable demo --sha256 $sha --trust-code --arena public --observe --action converse --resource converse=speech --project style --project mood
python -B $cli --config $cfg list
```

`active` 表示已注册。只有 PCS 签发 `converse` 才开始回放。默认使用本地 MOSS 回放，可用 `--settings` 指定只含 `{"provider":"replay-gpt"}` 的 UTF-8 文件切换为 GPT 回放。两个离线场景均不接麦克风或扬声器。联机模式需要明确配置音频和凭据文件，还会向相应供应商发送输入及获准上下文。只在允许披露这些信息的实例中授权。新供应商适配保持在插件内。

动作 ID 为 `ext.<实例>.<动作>/<代次>`。未声明资源时使用该实例的独立轨道 `ext.<实例>.<动作>`。声明 `resource` 的动作还须得到完全匹配的 `--resource 动作=资源`。例如同场域 `speech` 与内置 `speak` 互斥。多个实例可以注册，不能同时占用同一个有效资源。

## 分发、隔离和恢复

- `.pcsp` 为 UTF-8 JSON，仅含 `manifest` 和单文件标准 Base64 `payload`。支持 `native`、`python`、`node`。管理器 `pack --sdk` 把 Python 入口、`pcs_sdk.py` 和 `pcs_wire.py` 打进 zipapp。Node 可用同一选项把具名 SDK 导入替换为内联模块，详情见 [Node SDK](README.md#node-sdk)。宿主不执行安装脚本。
- `api` 固定整数 2。包版本为 1 至 40 位 ASCII 字母数字及 `.+_-`，以字母数字开头。短标识为小写 ASCII 字母开头的 1 至 24 位小写字母、数字、下划线或连字符，排除设备名。每包声明观察能力、至少一个动作或[仅授权账号交互](#仅授权账号交互)，最多八个动作。描述为 1 至 240 字节可打印文本。参数为平坦对象，属性最多 16 个，支持 string、boolean、integer、number。`required` 是属性名子集，`additionalProperties` 必须为 false。
- 整包上限 16 MiB，清单 32 KiB，期望配置 128 KiB，单实例设置 8 KiB，最多 32 个实例。`extensions.json` 顶层为 `{"version":2,"enabled":[...]}`。每项含 `id, instance, sha256, arena, actions, observe, storage, interpreter, settings, revision`，可附 `resources` 映射及 `projections` 类别数组。配置修订与动作修订相互独立。
- `install` 只保存摘要固定的包。`enable` 显式授权单场域实例。`list` 对照期望态与 `extensions.status.json` 的进程号、状态、代次、错误码。重载或换包先撤下旧目录并回收进程，重新校验摘要、授权和握手。失败后不重放动作。单实例故障隔离，整份配置无效时撤下全部进程扩展。`rollback` 需要另一个已安装的 v2 摘要和全部授权。详见[操作指南](README.md)。
- `state_schema` 为正 u32 且授予 `--storage` 时，`ctx.storage.load()` 与 `compare_exchange(expected, value)` 操作 `ext.<插件>.<实例>.<场域>` 的私有快照。单份不超过 256 KiB，初始修订 0，清空也递增。冲突后重读，换代或卸载保留，结构不兼容时拒载。快照不提供对话密级或加密保证，请勿保存凭据、原始媒体和敏感记忆。
- 只运行已审查的代码。进程拥有当前用户可用的操作系统权限。宿主清理环境变量，Python 使用隔离启动，Node 26 使用 `--permission --allow-net` 并放行入口文件读取。`--allow-net` 用于本地管道，也允许网络访问。`--offline` 约束宿主模型请求，无法阻止第三方程序自行联网。`--trust-code` 表示接受执行风险。

**从 beta.2 迁移** 时先停机备份，移出旧 `extensions.json`，按 v2 重构通信与取消逻辑，重新打包、核验、安装和逐项授权。v1 包与授权文件均拒载。不要仅改版本号，也不要自动转移执行授权。需要旧系统时从 Git 基线与匹配的实例备份整体恢复。

## 非 Rust 绑定的线协议

字段编号以 `pcs-plugin-protocol/pcs.proto` 为准。每个实例的 stdin 只接收一行 UTF-8 JSON，引导字段为 `control, data, token, generation`，含 LF 最多 8192 字节。不要记录或转发引导行。Windows 使用本机命名管道，Linux 与 macOS 使用 Unix 域套接字。标准输出不承载业务协议。

1. 分别连接两条双向字节流，5 秒内在每条连接首帧发送 `Hello`，携带 `api=2`、一次性令牌和正确的 `control` 布尔值。每帧为 4 字节大端无符号长度及 Protobuf `Envelope`，长度不含前缀。每帧必须包含当前 `generation` 和唯一合法的 `body`。省略 proto3 隐式默认值，禁止未知字段、重复单值或错误方向。JS 遇到超出精确范围的整数应拒绝或使用无损表示。
2. 控制通道上限 16 KiB。宿主发送 `Activate`，插件可在数据通道访问获准快照，10 秒内回 `Activated`。等宿主 `Start` 后才启动感知和动作。控制与数据之间没有先后保证，早到的 `Execute` 必须等待 `Start`，先到的 `Revoke` 必须立即生效。`Stop` 或任一连接断开时停止效果并收尾。
3. 控制通道还承载插件的 `Boundary`、`Renew` 及宿主的 `Grant`、`Revoke`。`expires_ms` 为 Unix 毫秒，接收时换算成最多 10 秒的单调时限。提前续租无需停止输出，`renewal=true` 的回执不得改变意图或解除阻塞。持续动作仍需在 60 秒看门狗到期前报告有效边界。不得用心跳替代授权。
4. 数据通道上限 1 MiB。宿主发送 `Execute`、`Project`、`Reply`，插件发送 `Observe`、`Load`、`Save`、`Report`、`Usage`、`Outcome`。服务请求编号按实例代次严格递增，`Reply.value_json` 是观察序号或 `{revision,value}`。参数与返回值各限 64 KiB。观察文本至多 16 KiB，最多四个二进制图像附件。不要让数据排队阻断控制读取。
5. 宿主按实例、场域和全局对观察去重限流。重复内容可能返回同一序号。SDK 还限制未决请求、队列和流量，过载时调用可失败或连接被关闭。原始协议错误只影响该实例，不自动复活旧任务。

## 静态 Rust 插件

`pcs-core::plugin` 仅供已审查的宿主内部装配使用，未向外部 SDK 导出 `ActionContext`、模型路由、总线、场域票据或注册器。`pcs-app.exe plugins` 只列出已链接实现。静态配置 `plugins.json` 保持自己的格式，例如 `{"version":1,"enabled":[{"id":"clock"}]}`，重启生效。`ext` 与 `ext.` 命名空间预留给进程扩展。静态代码无需更新进程协议号。

## 离线验收

在源码根目录使用 Python 3.11+、Node 26 和 Rust 1.96.0。下列专项覆盖真实子进程、认证、撤销和手写非法消息。直接签发的测试波次检验动作执行，不能据此推断模型主动选择该动作的概率。

```powershell
python -B dev/plugin-kit/test_pack.py -v
python -B dev/plugin-kit/test_sdk.py -v
cargo test --manifest-path dev/Cargo.toml --locked -p pcs-app --lib real_extension_actions -- --ignored
cargo test --manifest-path dev/Cargo.toml --locked -p pcs-app --lib real_composed_practice -- --ignored
cargo build --manifest-path dev/Cargo.toml --locked --release -p pcs-app
python -B dev/plugin-kit/smoke.py --binary dev/target/release/pcs-app.exe
```

## 可选的离散端口与替换授权

0.1.1-alpha 为 v2 增加可选字段。旧清单和授权继续按原规则执行。带新字段的包需要新版管理器和宿主。持续动作继续使用同一上下文、投影、边界与续权协议。

每个离散动作允许声明 `flow`，包含 `provides`、`accepts` 或两者。以下片段将一个整数节拍值变换为数值型的时长。

```json
{
  "name": "period",
  "description": "Convert tempo to milliseconds per beat.",
  "parameters": {"type":"object","properties":{"input":{"type":"integer"}},"required":["input"],"additionalProperties":false},
  "continuous": false,
  "flow": {
    "accepts": {"contract":"music.bpm@1","kind":"integer"},
    "provides": {"contract":"music.beat_ms@1","kind":"number"}
  }
}
```

协议名称由至少两个点分标识符、`@` 和 1 到 65535 的十进制版本组成，版本无前导零，点分部分最多 96 字节。每个标识符沿用动作标识符约束。类型为 `integer`、`number`、`boolean` 或 `string`。连接要求名称、版本和类型精确相等。提供者直接返回 JSON 标量。接收者的参数只允许一个必需的同型 `input`。末端可以返回普通工具结果。每步收发仍受 64 KiB 限制。处理传入数据时不得解释为指令、路由或凭据。数据流仅限无共享资源的离散动作。连续媒体仍走持续动作的本地会话。

1. 管理员用 `--action` 授动作，再分别用 `--share 动作=通道` 允许各端向同一通道收发。一端缺授权、不同场域、不同通道、契约不符均不会接通。一个通道中所有匹配方均可能收到该值。应按数据用途隔离通道，不能用通道区分同场域中的说话人。
2. 宿主从纯输出到纯输入枚举至多四个不同进程的简单路径。只广播完整组合，孤立和中间端口均不展示。一次目录最多 128 条组合，搜索最多展开 4096 个前缀。新实例引入超限时拒绝本次目录变更，不截掉原有动作。
3. `--effect 动作=用途` 是本机操作员对用途及可替换性的明确背书，最多 96 字节。只有每步背书、参数、资源、通道、数据契约、权限和顺序均等才可能合并。**同样的文字表示允许互换。** 若服务对象、数据归属或副作用不同，请使用不同用途或不授权。未背书的端点只用受限标识展示。插件自由描述不进入行动指令。
4. 对每次选中的组合，宿主以同一任务编号、调用权限和原场域逐步验权。接收者只获得自己的执行信封和固定参数。单步失败即停止，不重试已产生的效果。换代撤旧，后续步骤再次检查所有端点。外部返回值保留不可信标签。宿主技术经验只表示整条通路有无返回，不证明物理效果、社会接收或目标达成。
5. 历史与具体方法、场域和标签绑定。启用动机时，操作员认可的同用途方法可依据近期技术历史排序。冷启动按稳定方法键分配，唯一方法不会因失败消失。授权目录仍可见所有独立候选，只有认知提示收缩。技术经验不授予调用权。跨插件参数选择与调用权均由宿主限制，原生进程的操作系统能力仍由部署者负责。

[完整示例](examples/meter.json)包含三种端口。每个端口由一个实例实现，亦可分别写在不同包中。
