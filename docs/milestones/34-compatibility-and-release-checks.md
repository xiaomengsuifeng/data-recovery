# 兼容性、异常定位与统一发布检查

日期：2026-11-06。承接第 33 轮验收，保持恢复范围、只读源盘策略和已有资源门槛。

## 本轮目标与验证

1. 采集 COM/RPC 原生异常调用栈，区分应用、系统和外部注入路径；保留失败与诊断日志。不得用屏蔽异常代替定位。
2. 将缓存释放从 `sys._clear_type_cache` 迁移到有文档的兼容入口；保持成功替换大型结果后触发，取消和失败时不触发。验证缺少入口时的功能及真实循环资源。
3. 增加可滚动的文件详情，完整保留名称和路径，支持键盘与复制；验证超长、空值、Unicode、切换和关闭行为，以及原生界面缩放。
4. 提供统一包验收入口，串联严格测试、恢复集成和循环稳定性，记录阶段失败和清理；接入 Windows CI，明确本地与远端证据。
5. 检查实机条件，能够自动执行的只读界面检查先完成；实际拔盘、专用介质删除、坏盘、UAC 安全桌面操作须有相应介质和人工配合。

本轮工作区已有第 29–33 轮未提交改动，保留其内容。旧 ZIP 和验收报告冻结；新结果使用独立目录。Git 提交、推送与公开发布须按用户明确授权执行。

## 进展

- 已核对基线 217 个构建输入，与第 33 轮验收一致。
- 当前设备清单仅有 C、D 内置卷，用户明确选择“暂时不能，先完成软件与自动化验收”。Qt 本次检测到一个活动显示器，真实跨屏检查保留未验收。

## 实现与证据边界

`runtime_cache.py` 通过 `ctypes.pythonapi` 调用 CPython 文档化的 `PyType_ClearCache`（Stable ABI），代替私有 `sys._clear_type_cache`。PyDLL 保持 GIL；调用仍仅位于成功替换旧大型结果之后。非 CPython 或缺少符号时保留正常功能，不能沿用本次内存结论；实际调用异常不被吞掉。参考 [Python 3.13 C API](https://docs.python.org/3.13/c-api/type.html#c.PyType_ClearCache)。

`FileDetailsDialog` 使用只读、可滚动和可键盘选择的纯文本框，复制按钮使用原始字符串，避免显示控件对换行的规范化改变复制内容。切换候选和关闭主窗口会关闭旧详情。首轮测试发现详情与扫描说明按钮重名，已分别命名；原生检查又发现只读文本默认不能通过键盘跳至末尾，已显式启用键盘选择并补回归。失败证据保留，不以删除断言替代修复。

`run_package_acceptance.py --full-release` 串联 12 个阶段：启动、严格套件、PE 审计、FAT 扩展、三组 FAT32 内容恢复、100 轮原生循环、四档详情窗口。基础进程失败不会开始扩展阶段；每个扩展阶段检查退出码及报告内容，最终核对 ZIP、解压包、产品源码和测试工具均未变化。`release_checks.py` 定义固定工作量与报告断言，CI 复用该入口。

原生异常诊断仅写入本轮证据目录：`trace_rpc.cpp` 注册 Windows vectored exception handler，记录三个历史 COM/RPC 异常码的线程、调用地址、模块及偏移；始终返回 `EXCEPTION_CONTINUE_SEARCH`，不改变异常处理。人工构造的自测异常既留下栈又到达原有处理器，随后短测与冻结基线的 10 万条 × 100 轮均通过且异常栈日志为零字节。本次未复现，根因仍未确认，不据此关闭旧异常问题。旧 GPU Tweak III 环境未被强制关闭或改设置。参考 [Windows VEH](https://learn.microsoft.com/en-us/windows/win32/api/errhandlingapi/nf-errhandlingapi-addvectoredexceptionhandler) 与 [调用栈采集](https://learn.microsoft.com/en-us/windows/win32/debug/capturestackbacktrace)。

## 验收与交付

源码严格套件、当前源码循环、新包统一验收的最终结果写入 `artifacts/compatibility-release-20261106/`。新包名为 `ShiHui-0.3.0rc2-compatibility-20261106-windows-x64.zip`，构建后结果写入 ZIP 旁同名 `.validation.md`、`.validation.json` 和 `.sha256`，不回写已构建包。结果以这些报告绑定的实际 ZIP 为准。

本轮不执行实盘删除、拔盘、坏盘或安全桌面验收。真实跨显示器 DPI、远端 CI、Git 提交和推送只有实际完成后才能记为完成；当前本地软件工作不替代这些事项。
