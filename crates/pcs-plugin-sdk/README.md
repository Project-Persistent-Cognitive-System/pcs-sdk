# PCS Rust 插件开发

插件是独立可执行进程。新建项目只需依赖 SDK，保留 SDK、IPC 和协议三个同级目录。使用源码树时，这三个目录位于 `dev/plugin-kit/crates/`。从套件安装时按实际位置修改路径。插件的 Cargo 工作区单独维护 `Cargo.lock`。

```toml
[dependencies]
pcs-plugin-sdk = { path = "../pcs-plugin-sdk" }
tokio = { version = "1.40", features = ["macros", "rt"] }
serde_json = "1"
```

下列离散工具只在 PCS 派发 `read` 后返回自己的任务 ID。把编译好的二进制作为 `native` 包的单一入口，清单声明 `api = 2`、无参动作 `read`、`continuous = false`。打包前先把 Cargo 的产物复制到新目录，管理器拒绝硬链接。无参清单、构建和授权命令见[开发入口](../../PLUGIN_API.md#开发入口)。

```rust
use pcs_plugin_sdk::{ActionHandler, ActionResult, ActionSession, Result, Runtime};

struct Echo;

impl ActionHandler for Echo {
    async fn handle(&self, session: ActionSession) -> Result<ActionResult> {
        if session.action != "read" || !session.check() {
            return Err("inactive or unknown action".into());
        }
        Ok(serde_json::json!({"task": session.task}))
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    Runtime::run(Echo).await
}
```

## 生命周期

实现 `Plugin` 可以定义下列回调。只需要动作时使用上面的 `ActionHandler`，它自动实现 `Plugin`。

- `activate(ctx)` 校验 `ctx.settings` 与 `ctx.offline`。仅在获准时使用 `ctx.storage.load().await?` 或 `compare_exchange(revision, value)`。传 JSON null 会清空内容并保留递增版本。
- `sense(ctx)` 在宿主提交目录后启动。用 `ctx.observer.enabled()` 核对授权，再提交 `ctx.observer.observe(Observation::text("传感器读数已变化")).await?`。附件为 `Attachment { mime, data }`。返回的是感知序号，PCS 可保持沉默。
- `execute(session)` 一次处理一个动作。检查动作参数并在每个受控效果之前调用 `session.check()`。插件按本地时钟执行，热路径无需 IPC 或分配。不要逐帧传音视频或逐帧提交观察。
- `stop()` 释放连接和本地资源，须能容忍初始化失败。宿主可以强制终止失效进程。回调必须及时让出异步执行器，把阻塞调用移出 Tokio 工作线程。

## 持续任务

1. 读取 `session.context()` 取得最新授权快照。使用 `session.changed().await?` 等待变更。相邻更新可以合并。仅宿主决定哪些意图、风格、定性状态、目标、记忆和决策可见。撤权时销毁插件本地任务缓存。
2. 聚合转写等稳定语义后使用 `session.observe(Observation::uncertainty("缺少活动发生的时间")).await?`。宿主关联当前任务，按外部信息入队。重复和高频输入可能合并或拒绝。
3. 在自然边界调用 `session.boundary(committed, blocked).await?`，等待期间暂停执行。返回 `Phase::Running` 后读取新意图和修订号。阻塞时只能等待恢复再向宿主提交下一边界。交接时只上报已提交的前缀并返回。SDK 在连续执行期间提前申请同修订续期，无须人为制造边界。
4. `session.cancelled().await` 在取消、连接中断、租约到期或任务完成后返回。立即停止输出并丢弃未消费的缓存。硬撤销期间仅提供短暂的清理机会，不能依赖最终回执一定送达。
5. `session.report(Effect { start, end, evidence, text, estimated }).await?` 报告左闭右开区间。从零开始，在 `Evidence::Generated` 和 `Evidence::Executed` 两类中分别保持连续，文字不超过 4096 字节。先提交旧修订的记录，再请求新边界。SDK 填写当前任务、修订、代次和序号。第三方自报不会成为受信交付或目标完成证据。`session.usage(units)` 同样只上报外部用量。

完整参考实现见源码树的 `plugins/live-voice/`。其中供应商协议、回放时钟和本地消费记录都在插件内部。

## 传输及一致性

宿主通过标准输入传递单行引导数据，含两个私有端点、随机令牌和代次。引导完成后协议走两条独立本机连接。不要记录引导内容、凭据或授权快照。标准输出可与协议分开，宿主默认不收集调试输出。进程隔离不提供操作系统沙箱。

- `pcs-plugin-protocol/pcs.proto` 是线协议来源。Prost 生成的 Rust 源码随包提供。维护者更新协议时运行同目录下的 `regenerate.py`，同步开发套件中的 Python 与 Node 编解码器。普通开发者不需要 protoc。
- 每条连接先发送带对应通道标志的 Hello，后续每帧都绑定代次。严格使用 4 字节大端长度和 proto3 编码，省略隐式默认值。未定义消息、方向或通道不匹配、多重消息体、错误代次和超长帧会断开整个连接。
- 控制帧上限 16 KiB，数据帧上限 1 MiB。每方向队列最多 16 项，控制预算 64 KiB，数据预算 2 MiB。控制队列拥塞会关闭连接，数据上报可能返回忙。观察与私有存储共享最多八个未决请求。
- 各语言一致性向量使用示例代次 `a`、令牌 `t`、API 2 的控制连接 Hello，其完整帧十六进制为 `0000000c0a0161120708021201741801`。真实运行使用随机长令牌。
