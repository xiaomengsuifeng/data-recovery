# FAT32 TSK 辅助进程

`fat32_scan.cpp` 保持同一个上游 TSK image / filesystem 句柄，避免每个目录都启动新的 `fls` 进程而丢失父目录缓存。不修改或重新实现 TSK 的 FAT32 解析器。

在 Windows、已安装 Visual Studio C++ Build Tools 的环境中离线构建：

```powershell
.\.venv\Scripts\python.exe tools\build_fat32_helper.py --tsk-root <已解压固定TSK目录> --output <新的输出目录>
```

构建脚本通过 `tools/runtime-lock.json` 验证本地缓存的 4.15.0 源码和二进制归档，并逐文件验证输入 TSK。它使用官方头文件、现有 x86 `libtsk.lib`、同发行 DLL 的实际导出、MSVC x86 `/MD`，在输出目录生成临时导入库。`bin/` 含辅助进程及原发行运行依赖、`fls` / `icat`；`build-manifest.json` 记录编译工具、输入、头文件和输出摘要；`build-log.json` 记录实际命令和结果。输出目录必须不存在。构建不访问任何恢复源。

运行 `fat32-scan.exe --version` 得到 `The Sleuth Kit ver 4.15.0`。实际工作参数为 `image sector_size offset`；offset 是十进制扇区偏移，内部检查乘法溢出，固定 RAW 图像和 FAT32 文件系统。

stdin 为 UTF-8、LF 结尾的请求，单条最多 1 MiB：

```text
ROOT\t/
DIR\t<十进制inode>\t<绝对目录前缀/>
```

这里的 `\t` 表示实际 tab。前缀首尾为 `/`，拒绝 NUL、tab、CR、LF、冒号、反斜杠及 `.` / `..` 路径段。ROOT 等价于 `fls -r -d -m /`；DIR 等价于无递归、同时包含已分配和未分配条目的 `fls -m prefix image inode`。

每次先清除 TSK 错误状态，直接检查 `tsk_fs_fls` 返回值。stdout 是 TSK 原始 body bytes，末尾为 NUL + 十进制返回值 + LF；stderr 是原始诊断，末尾为 NUL + `END` + LF。两个流分别 flush。客户端必须同时读取两个流，并自行执行预算、取消和错误策略。stdin 始终使用二进制模式；TSK 调用期间 stdout / stderr 保持与 `fls` 相同的文本模式和 locale，flush 后临时切换二进制写入结束标记，再恢复文本模式。此切换必要：TSK 在 Windows 调用 `fwprintf`，全程二进制会输出含 NUL 的 UTF-16，破坏帧边界。辅助进程不对 TSK 输出字节解码或转码。

非法输入退出 2；启动失败非零退出；TSK 请求失败保留句柄以继续下一请求；完整请求之间的 EOF 正常关闭。ROOT 递归返回成功本身不证明所有子目录完整，客户端仍须按已有全范围逻辑逐目录核验，不能跳过目录或关闭孤立记录搜索。
