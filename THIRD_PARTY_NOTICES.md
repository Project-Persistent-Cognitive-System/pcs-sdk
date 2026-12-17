# PCS SDK 第三方来源与许可

## 源码包边界

`pcs-sdk-*.zip` 随附 [Apache-2.0 全文](LICENSE)。包内有管理器、SDK、协议与生成代码、示例、测试和文档。归档不含 Rust 依赖的源码或编译产物，也不含 Python、Node.js、编译器、宿主或预制插件。Python 运行库和管理器使用标准库，Node 示例使用内置的 `node:net`。

二次分发时按实际交付内容核对。Python `pack --sdk` 会复制 SDK 源文件，须随包提供其许可证。原生插件可能静态链接其他库，请依据最终工程的目标平台、特性及锁文件收集适用的许可证、版权和归属声明。下表不能替代该核对。

## 协议生成工具

[pcs.proto](crates/pcs-plugin-protocol/pcs.proto) 是本仓的协议源。以下工具在维护生成物时使用。

- [regenerate.py](crates/pcs-plugin-protocol/regenerate.py) 使用 [Prost 0.14.1](https://crates.io/crates/prost-build/0.14.1) 系列（Apache-2.0）生成 Rust 消息，通过 [protoc-bin-vendored 3.2.0](https://crates.io/crates/protoc-bin-vendored/3.2.0)（MIT）定位编译器。
- [generate_wire.py](generate_wire.py) 从描述符生成 Python 和 Node 字段表。上游 [protoc](https://github.com/protocolbuffers/protobuf/blob/main/LICENSE) 与 [Python protobuf](https://pypi.org/project/protobuf/6.33.5/) 采用 BSD-3-Clause。应用插件无需安装生成工具。

## Rust 构建依赖

下表列出 [Cargo.lock](Cargo.lock) 对应的直接及传递依赖，包括平台专属包和过程宏。链接指向对应版本的 crates.io 来源。许可表达式保留上游元数据中的并列条件和可选项。源码仓维护者更新锁后先运行 `cargo fetch --locked`，再用 `python -B -c "from ci.release import dependency_table; print(dependency_table())"` 的输出替换表格数据行。打包时会离线比对。

| 包与来源 | 版本 | SPDX |
| --- | --- | --- |
| [anyhow](https://crates.io/crates/anyhow/1.0.105) | `1.0.105` | `MIT OR Apache-2.0` |
| [bitflags](https://crates.io/crates/bitflags/2.13.2) | `2.13.2` | `MIT OR Apache-2.0` |
| [bumpalo](https://crates.io/crates/bumpalo/3.20.4) | `3.20.4` | `MIT OR Apache-2.0` |
| [bytes](https://crates.io/crates/bytes/1.12.2) | `1.12.2` | `MIT` |
| [cfg-if](https://crates.io/crates/cfg-if/1.0.5) | `1.0.5` | `MIT OR Apache-2.0` |
| [either](https://crates.io/crates/either/1.19.0) | `1.19.0` | `MIT OR Apache-2.0` |
| [errno](https://crates.io/crates/errno/0.3.15) | `0.3.15` | `MIT OR Apache-2.0` |
| [fastrand](https://crates.io/crates/fastrand/2.5.0) | `2.5.0` | `Apache-2.0 OR MIT` |
| [futures-core](https://crates.io/crates/futures-core/0.3.34) | `0.3.34` | `MIT OR Apache-2.0` |
| [futures-macro](https://crates.io/crates/futures-macro/0.3.34) | `0.3.34` | `MIT OR Apache-2.0` |
| [futures-sink](https://crates.io/crates/futures-sink/0.3.34) | `0.3.34` | `MIT OR Apache-2.0` |
| [futures-task](https://crates.io/crates/futures-task/0.3.34) | `0.3.34` | `MIT OR Apache-2.0` |
| [futures-util](https://crates.io/crates/futures-util/0.3.34) | `0.3.34` | `MIT OR Apache-2.0` |
| [getrandom](https://crates.io/crates/getrandom/0.2.17) | `0.2.17` | `MIT OR Apache-2.0` |
| [getrandom](https://crates.io/crates/getrandom/0.3.4) | `0.3.4` | `MIT OR Apache-2.0` |
| [itertools](https://crates.io/crates/itertools/0.14.0) | `0.14.0` | `MIT OR Apache-2.0` |
| [itoa](https://crates.io/crates/itoa/1.0.19) | `1.0.19` | `MIT OR Apache-2.0` |
| [js-sys](https://crates.io/crates/js-sys/0.3.105) | `0.3.105` | `MIT OR Apache-2.0` |
| [libc](https://crates.io/crates/libc/0.2.191) | `0.2.191` | `MIT OR Apache-2.0` |
| [linux-raw-sys](https://crates.io/crates/linux-raw-sys/0.4.15) | `0.4.15` | `Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT` |
| [memchr](https://crates.io/crates/memchr/2.8.3) | `2.8.3` | `Unlicense OR MIT` |
| [mio](https://crates.io/crates/mio/1.2.5) | `1.2.5` | `MIT` |
| [once_cell](https://crates.io/crates/once_cell/1.21.4) | `1.21.4` | `MIT OR Apache-2.0` |
| [pin-project-lite](https://crates.io/crates/pin-project-lite/0.2.18) | `0.2.18` | `Apache-2.0 OR MIT` |
| [proc-macro2](https://crates.io/crates/proc-macro2/1.0.107) | `1.0.107` | `MIT OR Apache-2.0` |
| [prost-derive](https://crates.io/crates/prost-derive/0.14.1) | `0.14.1` | `Apache-2.0` |
| [prost](https://crates.io/crates/prost/0.14.1) | `0.14.1` | `Apache-2.0` |
| [quote](https://crates.io/crates/quote/1.0.47) | `1.0.47` | `MIT OR Apache-2.0` |
| [r-efi](https://crates.io/crates/r-efi/5.3.0) | `5.3.0` | `MIT OR Apache-2.0 OR LGPL-2.1-or-later` |
| [rustix](https://crates.io/crates/rustix/0.38.44) | `0.38.44` | `Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT` |
| [rustversion](https://crates.io/crates/rustversion/1.0.23) | `1.0.23` | `MIT OR Apache-2.0` |
| [serde](https://crates.io/crates/serde/1.0.229) | `1.0.229` | `MIT OR Apache-2.0` |
| [serde_core](https://crates.io/crates/serde_core/1.0.229) | `1.0.229` | `MIT OR Apache-2.0` |
| [serde_derive](https://crates.io/crates/serde_derive/1.0.229) | `1.0.229` | `MIT OR Apache-2.0` |
| [serde_json](https://crates.io/crates/serde_json/1.0.154) | `1.0.154` | `MIT OR Apache-2.0` |
| [signal-hook-registry](https://crates.io/crates/signal-hook-registry/1.4.8) | `1.4.8` | `MIT OR Apache-2.0` |
| [slab](https://crates.io/crates/slab/0.4.12) | `0.4.12` | `MIT` |
| [socket2](https://crates.io/crates/socket2/0.6.5) | `0.6.5` | `MIT OR Apache-2.0` |
| [syn](https://crates.io/crates/syn/2.0.119) | `2.0.119` | `MIT OR Apache-2.0` |
| [syn](https://crates.io/crates/syn/3.0.10) | `3.0.10` | `MIT OR Apache-2.0` |
| [tempfile](https://crates.io/crates/tempfile/3.15.0) | `3.15.0` | `MIT OR Apache-2.0` |
| [tokio-macros](https://crates.io/crates/tokio-macros/2.7.2) | `2.7.2` | `MIT` |
| [tokio-util](https://crates.io/crates/tokio-util/0.7.19) | `0.7.19` | `MIT` |
| [tokio](https://crates.io/crates/tokio/1.53.3) | `1.53.3` | `MIT` |
| [unicode-ident](https://crates.io/crates/unicode-ident/1.0.27) | `1.0.27` | `(MIT OR Apache-2.0) AND Unicode-3.0` |
| [uuid](https://crates.io/crates/uuid/1.20.0) | `1.20.0` | `Apache-2.0 OR MIT` |
| [wasi](https://crates.io/crates/wasi/0.11.1+wasi-snapshot-preview1) | `0.11.1+wasi-snapshot-preview1` | `Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT` |
| [wasip2](https://crates.io/crates/wasip2/1.0.4+wasi-0.2.12) | `1.0.4+wasi-0.2.12` | `Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT` |
| [wasm-bindgen-macro-support](https://crates.io/crates/wasm-bindgen-macro-support/0.2.128) | `0.2.128` | `MIT OR Apache-2.0` |
| [wasm-bindgen-macro](https://crates.io/crates/wasm-bindgen-macro/0.2.128) | `0.2.128` | `MIT OR Apache-2.0` |
| [wasm-bindgen-shared](https://crates.io/crates/wasm-bindgen-shared/0.2.128) | `0.2.128` | `MIT OR Apache-2.0` |
| [wasm-bindgen](https://crates.io/crates/wasm-bindgen/0.2.128) | `0.2.128` | `MIT OR Apache-2.0` |
| [windows-link](https://crates.io/crates/windows-link/0.2.1) | `0.2.1` | `MIT OR Apache-2.0` |
| [windows-sys](https://crates.io/crates/windows-sys/0.52.0) | `0.52.0` | `MIT OR Apache-2.0` |
| [windows-sys](https://crates.io/crates/windows-sys/0.61.2) | `0.61.2` | `MIT OR Apache-2.0` |
| [windows-targets](https://crates.io/crates/windows-targets/0.52.6) | `0.52.6` | `MIT OR Apache-2.0` |
| [windows_aarch64_gnullvm](https://crates.io/crates/windows_aarch64_gnullvm/0.52.6) | `0.52.6` | `MIT OR Apache-2.0` |
| [windows_aarch64_msvc](https://crates.io/crates/windows_aarch64_msvc/0.52.6) | `0.52.6` | `MIT OR Apache-2.0` |
| [windows_i686_gnu](https://crates.io/crates/windows_i686_gnu/0.52.6) | `0.52.6` | `MIT OR Apache-2.0` |
| [windows_i686_gnullvm](https://crates.io/crates/windows_i686_gnullvm/0.52.6) | `0.52.6` | `MIT OR Apache-2.0` |
| [windows_i686_msvc](https://crates.io/crates/windows_i686_msvc/0.52.6) | `0.52.6` | `MIT OR Apache-2.0` |
| [windows_x86_64_gnu](https://crates.io/crates/windows_x86_64_gnu/0.52.6) | `0.52.6` | `MIT OR Apache-2.0` |
| [windows_x86_64_gnullvm](https://crates.io/crates/windows_x86_64_gnullvm/0.52.6) | `0.52.6` | `MIT OR Apache-2.0` |
| [windows_x86_64_msvc](https://crates.io/crates/windows_x86_64_msvc/0.52.6) | `0.52.6` | `MIT OR Apache-2.0` |
| [wit-bindgen](https://crates.io/crates/wit-bindgen/0.57.1) | `0.57.1` | `Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT` |
| [zmij](https://crates.io/crates/zmij/1.0.23) | `1.0.23` | `MIT` |
