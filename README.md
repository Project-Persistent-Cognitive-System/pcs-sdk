# PCS 进程插件上手指南 v2

这套工具把一份清单和一个入口文件打成 `.pcsp`。安装只保存包。你可以在 PCS 运行时给实例授权、换包、重载或停用，无需重新编译宿主。编写新插件时请看 [插件 API、生命周期与通信协议](PLUGIN_API.md)。

本仓库的 SDK、管理器、协议、示例和文档以 [Apache-2.0](LICENSE) 授权。独立发行的是源码包。归档内的[第三方说明](THIRD_PARTY_NOTICES.md)列出构建依赖、生成工具及其许可来源。

**只运行你信任的代码。** 进程插件以当前操作系统用户的权限运行。PCS 约束通过自身接口提交的感知、动作和快照，无法阻止程序自行读文件、联网或启动其他进程。`--offline` 控制 PCS 的模型请求，`--trust-code` 表示你接受执行代码的风险。两者都不提供操作系统沙箱。请在本人独占的目录中试用，避免使用管理员账户。

**beta.2 升级** 请先停机备份，移出旧的 `extensions.json`。本版只接受 `api: 2` 的包和 `version: 2` 的进程配置。旧包须基于 v2 SDK 重建并重新安装、授权。只改数字无法切换协议。静态装配的 `plugins.json` 与进程配置独立。

**实例设置** 支持在 v2 清单中声明 `settings_schema` 和 `ui_schema`。计数器提供首次观察开关，语音包提供运行模式、尾静音、GPT 音色与独立密钥、音频上传。先用本机管理器启用实例，再按 [声明式实例设置](PLUGIN_API.md#声明式实例设置) 校验、预览和确认保存。现有无表单的 v2 包保持可运行。不要在授权文件中保存密钥，分发时排除 `extensions-private.d`。

## 选择示例

| 需求 | 示例 | 操作要点 |
|---|---|---|
| 只提交观察 | [sensor.py](examples/sensor.py) 与 [sensor.json](examples/sensor.json) | Python 使用 `pack --sdk`，只授权 `--observe`，设置 `{"announce":true}` 后可提交一次模拟就绪事件 |
| 离散工具 | [counter.py](examples/counter.py) 与 [counter.json](examples/counter.json) | `read` 读取初始化次数，可独立授权存储 |
| 持续控制器 | [pulse.mjs](examples/pulse.mjs) 与 [pulse.json](examples/pulse.json) | 单文件 Node 26 示例，按十个本地步骤提交边界，未获许可时停止 |
| 原生全双工回放 | 测试包 `live-voice.pcsp` | `--action converse --resource converse=speech`，由宿主仲裁同场域的语音资源。仅模拟播放，接入方法见[开发契约](PLUGIN_API.md) |

## 第一次热插拔

需要支持进程插件的 PCS、Python 3.10+ 和 PowerShell。Node 示例另需 Node.js 26。CLI 和 Python SDK 都只用标准库。以下操作用两个窗口，在一份全新的测试实例上完成。第一个窗口保持 PCS 运行，第二个窗口管理插件。

| 使用方式 | 两个窗口的工作目录 | 窗口一启动命令 | 窗口二配置路径 |
|---|---|---|---|
| 已解压的带 `plugin-kit` 测试包 | 包根目录 | `.\Start.cmd` | `$cfg = ".\instance\config"` |
| 已构建 release 的源码树 | 仓库的 `dev` 目录 | `.\target\release\pcs-app.exe --config .\.local\plugin-demo\config --offline` | `$cfg = ".\.local\plugin-demo\config"` |

等窗口一提示就绪。在窗口二先执行表格中的 `$cfg = ...`，再按顺序运行下面的命令。遇到非零退出码先停下排查。路径可以含空格和中文。

### 1. 打包并检查

```powershell
$kit = ".\plugin-kit"
$cli = "$kit\pcs_plugin.py"
$work = (New-Item -ItemType Directory -Path (Join-Path $env:TEMP "pcs-kit-$([guid]::NewGuid())")).FullName
$counter = Join-Path $work "counter.pcsp"
python -B $cli pack "$kit\examples\counter.json" "$kit\examples\counter.py" $counter --sdk
python -B $cli inspect $counter
$hash = (Get-FileHash -Algorithm SHA256 $counter).Hash.ToLowerInvariant()
```

[`counter.py`](examples/counter.py) 导入 [`pcs_sdk.py`](pcs_sdk.py)。`--sdk` 把入口、SDK 和[生成的消息表与编解码器](pcs_wire.py)按固定文件名打成 Python 可运行的 zipapp，目标机器仍需 Python。清单见 [`counter.json`](examples/counter.json)。`pack` 拒绝覆盖已有输出，`inspect` 校验格式并展示清单和摘要，两者都不会执行插件入口。

这里直接计算本地自制包的摘要。**收到别人的包时**，先从可信渠道独立取得 64 位小写 SHA256，和实际文件核对，并审查来源及代码。把可信摘要传给后续命令。摘要只能确认字节一致，无法验证发布者身份。

### 2. 安装并授予最低权限

```powershell
python -B $cli --config $cfg install $counter --sha256 $hash
python -B $cli --config $cfg list
python -B $cli --config $cfg enable desk --sha256 $hash --arena public --action read --storage --trust-code
python -B $cli --config $cfg list
```

第一次 `list` 应在 `installed` 中看到包。授权命令只更新 `desired` 期望配置，`runtime_confirmed: false` 表示仍要核对宿主。稍等再运行 `list`，确认 `last_status.error` 为空，`last_status.instances` 中的 `desk` 对应相同摘要且 `state` 变成 `active`。记下它的 `generation`。此时宿主已收到初始化完成的回执并接受目录，插件仍可能在运行中退出。首次写入期望配置前，`last_status` 可以为空。停止宿主后磁盘上的旧报告不能证明进程仍在运行。

`counter` 是插件 ID，`desk` 是这个实例的名字，`read` 是获准的离散动作，参数为 `{}`。它统计初始化次数。授予 `--storage` 后可跨重载保留计数。示例默认没有感知权限，不会自动发消息。如果希望首次初始化时提交一次观察，在**新实例首次启用时**另加 `--observe --settings 文件路径`，文件内容为 `{"announce":true}`，同时保留 `--storage`。观察进入路由不保证产生回复。

### 3. 同一宿主重载并加装另一种语言

```powershell
python -B $cli --config $cfg reload desk
python -B $cli --config $cfg list
```

核对 `desk` 的 `revision` 已增加，等宿主报告新的 `generation` 且状态为 `active` 后继续。修改源码后要重新打包、安装并显式启用新摘要。原样重载只会使用已批准的包。

```powershell
$pulse = Join-Path $work "pulse.pcsp"
python -B $cli pack "$kit\examples\pulse.json" "$kit\examples\pulse.mjs" $pulse --sdk
$pulseHash = (Get-FileHash -Algorithm SHA256 $pulse).Hash.ToLowerInvariant()
python -B $cli --config $cfg install $pulse --sha256 $pulseHash
python -B $cli --config $cfg enable simulator --sha256 $pulseHash --arena public --action run --trust-code
python -B $cli --config $cfg list
```

[`pulse.mjs`](examples/pulse.mjs) 使用 Node SDK，清单见 [`pulse.json`](examples/pulse.json)。应能同时看到两个活跃实例。若 PCS 选择持续动作 `run`，它在本地模拟每段十步，每段结束后等待新的授权。参数示例为 `{"steps":3}`，可选 1 至 10 段。它不会连接真实设备。加载成功只验证可用性，离线模型不保证选择示例动作。

### 4. 热拔出并移除包

```powershell
python -B $cli --config $cfg disable simulator
python -B $cli --config $cfg list
```

确认宿主报告里已没有 `simulator`，`desk` 仍然活跃。再继续操作。

```powershell
python -B $cli --config $cfg uninstall --sha256 $pulseHash
python -B $cli --config $cfg disable desk
python -B $cli --config $cfg list
```

等 `desk` 也从宿主报告中消失后，运行 `python -B $cli --config $cfg uninstall --sha256 $hash`。停用撤销整条授权，卸载移除未被期望配置引用的包，两者都保留快照。最后在窗口一输入 `:quit`，等待有序退出。

## Node SDK

Node 26 加载 ESM，入口和 TypeScript 声明由根目录的 `@pcs/plugin-sdk` 导出。可在开发项目中安装已检出的固定版本（`npm install --ignore-scripts /path/to/pcs-sdk`）。运行期仅用 Node 内置模块。最小模板如下，清单参见 [sensor.json](examples/sensor.json)，将 runtime 改为 node。

```js
import { serve } from "@pcs/plugin-sdk";

await serve({
  async sense(ctx) {
    if (ctx.settings.announce === true) await ctx.observe("模拟传感器已就绪。");
  }
});
```

用 `python -B pcs_plugin.py pack manifest.json entry.mjs output.pcsp --sdk` 内嵌 SDK，不读取入口的依赖树。多文件或 TypeScript 项目先自行合并成单个 ESM，保留一条独占一行的具名 SDK 导入，例如使用构建器的 `--external:@pcs/plugin-sdk` 选项。完整输出若已打包所有依赖则省略 `--sdk`。打包器不执行代码、不安装 npm 包，不接受指向子目录的运行期相对导入作为依赖清单。

- [类型声明](node/index.d.mts)定义插件钩子。`activate(ctx)` 在 8 秒内完成，允许使用已授权的 `storage.load()` 和 `storage.compareExchange(revision,value)`。启动且授权后运行 `sense(ctx)`，`await ctx.observe(content, attachments?)` 返回路由序号。至多 8 个服务请求并发，单次限时 8 秒。
- `execute(session)` 返回 JSON 或抛错。每次外部效果前调用 `session.check()`。按 `session.signal` 取消任务，按 `ctx.signal` 停止实例，`stop()` 在 750 ms 内回收资源。不要阻塞事件循环。
- `await session.boundary(committed,blocked?)` 暂停执行并接受修订，返回 running、blocked 或 yielding。blocked 仍可再请求边界，yielding 只能补报已承诺的前缀。续租不替代边界。`session.context()` 获取授权投影，`await session.changed(version)` 等待更新。通过 `report({start,end,evidence,text})` 分别提交 generated 或 executed 连续前缀，`usage(units)` 单独报告用量。
- `port(ctx,frame)` 处理宿主请求或事件，`ctx.ports.send(channel,json,data?)` 发送事件。二进制载荷不写日志。授权、会话、原生目录及跨语言限制见[扩展契约](PLUGIN_API.md#可选通信扩展)。

## Python SDK

实现 `Plugin` 的异步钩子，调用 `MyPlugin().run()`。进程收到宿主引导后自动建立控制与数据连接。Windows 使用 Python 默认的 Proactor 事件循环，Unix 使用域套接字。请勿阻塞事件循环、吞掉任务取消或自行启动第二个会话。

- `activate(ctx)` 在 8 秒内完成初始化。若 `ctx.storage` 已授权，可调用 `await ctx.load()` 和 `await ctx.save(expected_revision, value)`。初值是 `{"revision":0,"value":null}`。写入冲突应重读再合并，传 `None` 清空仍递增。私有快照最多 256 KiB，不放密钥、对话或受限记忆。
- `sense(ctx)` 在启动且获准后运行。用 `await ctx.observe(text, [image("image/png", raw_bytes)])` 提交有意义的变化，`image` 从 `pcs_sdk` 导入，附件可省略。观察回执只含序号。`ctx.settings` 提供实例选项，`ctx.offline` 为离线约定。SDK 限制未决服务请求，单次超时 10 秒。
- `execute(ctx, task)` 核对 `task.action`、`task.args` 和 `task.continuous` 后处理任务。每次产生效果前调用 `task.check()`，失权时抛出 `PermissionError`。持续任务在自然边界调用 `await task.boundary(committed, blocked=False)`，仅在 `running` 时继续，`blocked` 等待允许恢复的边界，`yielding` 只返回已有前缀回执。普通授权提前续期由 SDK 处理。
- `task.view` 是最新获准投影，含 `version`、`intent` 等字段，`task.instruction` 是边界指令。使用 `await task.observe(text, uncertainty=True)` 关联活动。用 `task.report(start, end, text, executed=True, estimated=False)` 上报已执行前缀，生成进度则用 `executed=False`。两条序列分别从零连续推进。用 `task.usage(units)` 报告插件用量。三者均无权确认目标完成。
- 任务返回可序列化的 JSON 值。取消时在 `finally` 中停止局部操作并清空待输出内容。`stop()` 收尾时不能依赖宿主服务，初始化失败也应能安全调用。

## 分发、升级与回退

- `pack --sdk` 会将 `pcs_sdk.py` 和 `pcs_wire.py` 复制进 Python 插件，或将 Node SDK 内嵌到 ESM 入口。对外分发时，请在 `.pcsp` 旁附上 [LICENSE](LICENSE)，保留适用的声明并标注对 SDK 文件的修改。原生插件还须核对实际随二进制分发的依赖。独立插件自身的许可证由其权利人指定。
- 对外分发 `.pcsp`、版本说明、所需运行时和可信摘要。原生程序还需匹配操作系统和处理器。不要分发实例目录、授权、配对材料或快照。第三方依赖需由开发者预先打进单文件，工具不会联网安装。
- 包缓存位于配置目录的 `extensions/<sha256>.pcsp`。升级时保留旧包，安装新版后对同一实例重新执行 `enable`，传入**新摘要和全部授权**。同一实例切换到另一个插件 ID 前先停用。回退时对已启用的同一插件使用 `rollback`，指定另一个已安装的摘要。工具不会根据版本号自动挑选旧版。
- 例如在上面的 `desk` 已升级且旧包仍在时，运行 `python -B $cli --config $cfg rollback desk --sha256 $hash --arena public --action read --storage --trust-code`。这只回退代码与实例配置。快照不会倒退，版本不兼容时请停机并恢复匹配备份。升级前先正常退出并备份完整实例和外置数据。
- `extensions.json` 是期望配置。工具以文件锁协调写入并原子替换，快速连续修改可能只应用最终状态。重要切换之间用 `list` 核对 `extensions.status.json` 的最近报告。不要与 CLI 同时手改文件。`plugins.json` 和 `pcs-app.exe plugins` 用于静态插件。

## 常用参数与故障

| 场景 | 操作 |
|---|---|
| 权限调整 | 重新执行 `enable INSTANCE` 或 `rollback INSTANCE`。必填 `--sha256`、`--arena` 和 `--trust-code`，场域从 `public`、`group`、`private` 中选一个。可用 `--observe` 或一项以上 `--action NAME`，也可用 `--feature interaction.v1` [仅授权账号交互](PLUGIN_API.md#仅授权账号交互)。仅可授予清单声明的能力。 |
| 资源与投影 | 清单动作声明了 `resource` 时，启用该动作必须同时给出 `--resource ACTION=ID`。授予持续动作后可逐项加 `--project style`、`--project mood`、`--project goals`、`--project memories`、`--project decisions`，默认均不授予。启用与回退都要完整重授。 |
| 运行时与配置 | `--interpreter` 指向可信解释器绝对路径。默认 Python 使用当前解释器，Node 查找 PATH 中的绝对目录，原生程序省略此项。Node 的 `--allow-net` 用于连接本地管道，同时允许联网。`--settings` 指向无 BOM 的 UTF-8 JSON 对象文件，紧凑编码最多 8 KiB，省略即空对象。请勿存密钥。 |
| 文件拒绝或摘要不符 | 使用已存在的配置目录，检查路径中是否有 `..`、重定向、链接或保留设备名。整包最多 16 MiB。不要原地编辑已安装包，重新取得可信版本。宿主加载时校验摘要，不持续扫描包内容。 |
| 长时间 `starting` 或 `failed` | 检查最近报告的全局和实例 `error`、解释器、摘要、权限和状态版本。换包时先撤销旧实例。新包失败需显式恢复，避免重放可能已发生的动作。修复后用 `reload` 重试同一授权，或重新 `enable`。 |
| 全局配置错误 | 期望配置无法读取或解析时宿主会撤下全部进程插件。先核对路径和文件权限，再从可靠备份修复。`last_status.error` 为 `stopped` 表示宿主已停机。 |
| 本地诊断 | 测试包根目录可运行 `.\pcs-app.exe --config $cfg --offline --check-only` 做预检。预检不证明握手和动作执行成功。用 `python -B $cli --help` 或 `python -B $cli enable --help` 查看命令。 |

## 源码维护

只有协议维护者需要 protoc 和 Python protobuf。修改 `crates/pcs-plugin-protocol/pcs.proto` 后，从 SDK 根目录执行 `python -B generate_wire.py --protoc <protoc路径>`，同时更新 Python 和 Node 内嵌的字段表。附加 `--check` 可只检验生成物是否同步。普通包作者直接使用随套件分发的文件。运行验证命令见[离线验收](PLUGIN_API.md#离线验收)。

## 从已授权端口组合一项新能力

在开发套件目录运行以下 PowerShell。请先把 `$config` 改为自己测试实例的配置目录。示例没有联网、音频设备或模型依赖。启动实例后，授权方能看到一条以 `ext.route.data.` 开头的动作。输入参数 `{"bpm":96}` 的末端结果应为每拍 625 毫秒、每四拍 2500 毫秒。

```powershell
$config = (Resolve-Path "../config").Path
python -B pcs_plugin.py pack examples/meter.json examples/meter.py meter.pcsp --sdk
$sha = (Get-FileHash -Algorithm SHA256 meter.pcsp).Hash.ToLowerInvariant()
python -B pcs_plugin.py --config $config install meter.pcsp --sha256 $sha
python -B pcs_plugin.py --config $config enable tempo --sha256 $sha --trust-code --arena private --action tempo --share tempo=music --effect "tempo=给定每分钟节拍数"
python -B pcs_plugin.py --config $config enable period --sha256 $sha --trust-code --arena private --action period --share period=music --effect "period=换算单拍时长"
python -B pcs_plugin.py --config $config enable bar --sha256 $sha --trust-code --arena private --action bar --share bar=music --effect "bar=测出四拍一小节的毫秒数"
python -B pcs_plugin.py --config $config list
```

`--share` 授予实际的数据传递权，`--effect` 指定可信用途并允许相同用途与契约的端点互换。只把允许彼此收发数据的动作放进同一个场域和通道。进程不能自行指定下一跳。停用任意必要步骤撤销整个组合，重启同一版本的实例仍需使用新动作标识。撤权验证可以运行 `python -B pcs_plugin.py --config $config disable period`。完整规则见开发契约的“可选的离散端口与替换授权”。

## 独立仓库校验

在开发套件根目录使用 Rust 1.96.0。运行以下命令可在不启动宿主时检查协议、分发及 SDK。命令假设依赖已缓存，生成物检查还需要 Python protobuf 与 protoc。

~~~powershell
cargo fmt --all --check
cargo test --offline --locked --workspace --all-targets
cargo clippy --offline --locked --workspace --all-targets -- -D warnings -D dead_code -D unused_imports
python -B -m unittest test_pack test_sdk
python -B generate_wire.py --check --protoc <protoc路径>
~~~

独立下载时可以通过环境变量 PCS_TEST_TEMPLATES 指向同一版本主仓库的 dev/config 目录运行 smoke.py。只使用不含真实凭据的模板。主仓库集成检验另跑真实进程、撤权、重启及设备替身。子模块版本由提交号固定，工作区按插件 v2 的线协议协商。不要向独立包添加认知层依赖。
