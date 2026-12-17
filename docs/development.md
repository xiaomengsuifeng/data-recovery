# 拾回 Rust 开发说明

产品代码位于 `rust/`。`core` 负责镜像格式、文件系统和内容校验，`platform` 负责文件、路径和系统访问，`protocol` 定义进程协议，`engine` 提供 `recovery` 与桌面工作进程，`desktop` 提供 Windows 原生窗口。

## 本地构建

使用支持 Rust 2024 的稳定版工具链。Windows 使用 x64 MSVC 工具链和 Windows SDK。构建内置 SQLite 需要 C 编译器。下列命令从仓库根目录执行。

```powershell
cargo build --manifest-path rust/Cargo.toml --workspace --release --locked
.\rust\target\release\recovery.exe doctor
.\rust\target\release\shihui.exe
```

桌面启动同目录的 `recovery.exe --desktop-worker`。请成对更新两个程序。默认构建不启用 QA 特性。已有锁定依赖和本地缓存时可加 `--offline`。内部候选包还核对离线源码、锁定依赖、许可与解压后的程序摘要，详见[第 62 号里程碑](milestones/62-rust-r11-retirement.md)。

## 检查

```powershell
cargo fmt --manifest-path rust/Cargo.toml --all -- --check
cargo clippy --manifest-path rust/Cargo.toml --workspace --locked --all-targets -- -D warnings
cargo clippy --manifest-path rust/Cargo.toml --workspace --locked --all-targets --all-features -- -D warnings
cargo test --manifest-path rust/Cargo.toml --workspace --release --locked --all-features
python -B -m unittest discover -s tests -p "test_rust_*.py"
```

[持续集成](../.github/workflows/tests.yml)分别在 Windows 和 Ubuntu 检查工作区，默认构建使用单独的目标目录并执行 `doctor`。Win32 窗口只在 Windows 构建。不要分发带 QA 特性的程序。

## 独立验收工具

Python 和 PowerShell 只用于开发验收。`tests/` 保留独立的 FAT 镜像构造器、测试数据说明与验收工具测试。`tools/` 负责生成样本、运行程序、比对结果和检查资源占用。普通 Rust 构建不依赖这些脚本。

诊断脚本单测使用 Python 3.13 标准库。部分图像样本生成需要 Pillow 或 PySide6。`check_rust_jpeg_risks.py` 接受当前引擎、参考引擎、已冻结的覆盖样本和新的工作目录。若明确同意后的导出失败，子目录中的 `failed.json` 保留命令、退出码、异常和标准输出、错误输出。

历史对照工具需要另存的冻结程序及固定样本。它们只在对应程序的独立进程里调用旧引擎。新检出仓库不包含冻结包、镜像、用户会话或本地验收记录。复验时先核对样本和程序摘要，历史记录见[验收手册](plans/2026-12-15-rust-acceptance.md)。
