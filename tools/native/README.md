# FAT32 TSK 辅助进程

`fat32_scan.cpp` 保持同一个上游 TSK image / filesystem 句柄，避免每个目录都启动新的 `fls` 进程而丢失父目录缓存。目录解析继续使用固定 TSK 4.15.0；辅助进程补充活动 FAT 只读适配和残留簇链提取。

在 Windows、已安装 Visual Studio C++ Build Tools 的环境中离线构建：

```powershell
.\.venv\Scripts\python.exe tools\build_fat32_helper.py --tsk-root <已解压固定TSK目录> --output <新的输出目录>
```

构建脚本通过 `tools/runtime-lock.json` 验证本地缓存的 4.15.0 源码和二进制归档，并逐文件验证输入 TSK。它使用官方头文件、现有 x86 `libtsk.lib`、同发行 DLL 的实际导出、MSVC x86 `/MD`，在输出目录生成临时导入库。`bin/` 含辅助进程及原发行运行依赖、`fls` / `icat`；`build-manifest.json` 记录编译工具、输入、头文件和输出摘要；`build-log.json` 记录实际命令和结果。输出目录必须不存在。构建不访问任何恢复源。

每次构建还编译 `test_fat32_io.cpp`：它包含同一份生产源码，通过独立测试程序在 raw image reader 下方注入错误、EOF 和短读。生产程序没有故障注入参数。构建使用 `test_fat32_io.py` 运行 15 条真实产品失败路径（几何、文件系统打开、提取、清零链 icat、连续两次目录请求）及 36 条对齐读取/持续失败状态检查；任何失败都终止构建。清单中的 `io_gate` 绑定 `io-test/test-fat32-io.exe` 和 `io-test-result.json` 摘要，输入同时绑定测试源码及独立 fixture。测试程序留在构建证据目录，不进入发行引擎目录。

运行 `fat32-scan.exe --version` 得到 `The Sleuth Kit ver 4.15.0`，`--capabilities` 得到 `fat32-recovery-v3`。构建脚本核对两项并记录到清单；客户端必须检测能力，不能仅凭 TSK 版本认定旧 helper 支持增强提取。会话参数为 `image sector_size offset`；offset 是十进制扇区偏移，内部检查乘法溢出，固定 RAW 图像和 FAT32 文件系统。

打开文件系统前验证 FAT32 几何与源长度。关闭 FAT 镜像时，使用 BPB 指定的活动表；external-image 适配仅将 FAT0 范围的读取映射到活动 FAT，其余地址保持原样。映射在 TSK 构建分配和目录缓存前生效，原始镜像只读，未写入或修补。支持 512/1024/2048/4096 字节扇区及合法的 1–128 扇区/簇组合（最大 512 KiB/簇）。

v3 还支持损坏主引导的只读备份解释：仅检查保留区内第 6 扇区和主 BPB 的备份指针，备份必须自洽且唯一。有效主引导始终优先；主引导声明越界时不切换备份。已识别为 NTFS/exFAT/FAT12/16 的卷不套用此流程。选择备份后只在读取视图中替换主引导扇区，源文件不变；冲突、短读或 I/O 错误失败。它不修复源盘、不搜索任意丢失分区，也不能恢复同时损坏的主备份。

固定 TSK 4.15.0 的非整扇区读分支可能把底层失败当作完整返回；因此新增原始读取统一请求完整对齐扇区，验证长度和错误状态后才复制给调用方。适配层遇到失败还会清零缓冲、持续标记该句柄失败，直到进程结束；文件系统打开、每次目录请求和提取完成后均独立检查此标记。即使上游吞掉读错误或留下缓存，后续请求也不能报告成功。

stdin 为 UTF-8、LF 结尾的请求，单条最多 1 MiB：

```text
ROOT\t/
DIR\t<十进制inode>\t<绝对目录前缀/>
```

这里的 `\t` 表示实际 tab。前缀首尾为 `/`，拒绝 NUL、tab、CR、LF、冒号、反斜杠及 `.` / `..` 路径段。ROOT 等价于 `fls -r -d -m /`；DIR 等价于无递归、同时包含已分配和未分配条目的 `fls -m prefix image inode`。

每次先清除 TSK 错误状态，直接检查 `tsk_fs_fls` 返回值。stdout 是 TSK 原始 body bytes，末尾为 NUL + 十进制返回值 + LF；stderr 是原始诊断，末尾为 NUL + `END` + LF。两个流分别 flush。客户端必须同时读取两个流，并自行执行预算、取消和错误策略。stdin 始终使用二进制模式；TSK 调用期间 stdout / stderr 保持与 `fls` 相同的文本模式和 locale，flush 后临时切换二进制写入结束标记，再恢复文本模式。此切换必要：TSK 在 Windows 调用 `fwprintf`，全程二进制会输出含 NUL 的 UTF-16，破坏帧边界。辅助进程不对 TSK 输出字节解码或转码。

非法输入退出 2；启动失败非零退出；TSK 请求失败保留句柄以继续下一请求；完整请求之间的 EOF 正常关闭。ROOT 递归返回成功本身不证明所有子目录完整，客户端仍须按已有全范围逻辑逐目录核验，不能跳过目录或关闭孤立记录搜索。

文件提取使用独立进程：

```text
fat32-scan.exe --extract <image> <sector_size> <offset> <inode>
```

stdout 是原始二进制内容，没有会话帧；错误写到 stderr 并非零退出。只允许已删除普通文件记录。起始 FAT 项已清零时保留上游空闲簇恢复启发式；起始项非零时先完整核验残留链，再逐簇读取精确的目录项长度。核验包含簇范围、防环、坏簇/保留项、提前截断、记录长度所需簇数和末尾 EOC；启用 FAT 镜像时，链上的每个 FAT 项必须在所有副本一致（忽略 FAT32 保留高 4 位）。不一致或损坏时失败，不能静默退回连续猜测。链核验失败不输出内容；实际内容读取或输出失败可能留下部分字节，由客户端保留为部分结果并记录错误。

完整链和正确长度都不能证明原件未被覆盖或簇未被重新使用，因此成功退出仍是“待核对内容”。清零的碎片链也不能凭空重建。客户端继续负责源身份、取消、时间与结果预算，以及恢复后状态分类。

独立真实 helper 验收（不会被普通 Python 单测自动收集）：

```powershell
$env:SHIHUI_FAT32_HELPER = (Resolve-Path <新构建目录>/bin/fat32-scan.exe).Path
$env:SHIHUI_FAT32_NATIVE_RESULT = '<新的结果JSON路径>'
.\.venv\Scripts\python.exe -B tools/native/test_fat32_features.py
```

缺失 helper 环境变量或无效 binary 会报错，不跳过。脚本验证 mirrored/active0/active1、原始/偏移镜像、900 字节保留碎片链、清零链、中文、空文件、删除目录、损坏链拒绝和源 SHA256 不变；独立稀疏样本覆盖 64 KiB 和 512 KiB 簇及活动 FAT1。大簇目录验收使用 DIR 请求，不将几何/读取验收冒充 32 GiB 全盘扫描。JSON 记录每次真实调用退出码、字节数、输出摘要及诊断。脚本在源码中使用 `tests/fat32_fixture.py`，在交付包 `validation/` 中使用同目录的固定 fixture；所有临时镜像由脚本创建和清理，不访问物理设备。
