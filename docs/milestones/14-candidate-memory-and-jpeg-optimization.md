# 候选表内存、排序与 JPEG 扫描优化

日期：2026-10-23。基线为 `69f4718342c8b001ebea4057012180fa83f975ac`，承接[上一轮性能与可靠性优化](13-project-optimization.md)。本轮减少候选表缓存和排序开销，修复大文件大小混排，并优化 JPEG 扫描去重。没有新增依赖，版本仍为 `0.3.0rc2`。

## 实现与行为

- **候选表缓存**：每行只解析一次路径，在本次重置范围内共享重复目录；大小写折叠没有改变内容时复用原字符串。没有全局驻留缓存。候选字典仍复制，显示、搜索和选择状态同步替换；准备新数据失败时保留旧模型及选择。
- **排序**：从已有缓存直接比较，减少经 Qt 反复访问 `data()` 的开销。ASCII 使用字符串比较，其余字符串按 UTF-16 代码单元比较，保留中文、emoji、代理码元和同值项顺序。非默认排序角色、大小写或 locale 配置回退 Qt 原生实现。覆写入口及配置语义参考 [Qt 的 QSortFilterProxyModel 文档](https://doc.qt.io/qtforpython-6/PySide6/QtCore/QSortFilterProxyModel.html)，实际顺序由原生代理差分回归核验。
- **大小排序修复**：在本机 PySide6/Qt 6.8.3 中，原生比较 `2 < 2147483648` 返回错误结果，混合不同整数宽度时文件大小顺序异常。现在默认大小列直接比较 Python 整数，回归覆盖 `2^31`、`2^53`、`2^62` 附近值及同值项，不经浮点数转换。原生复现脚本和 JSON 保存在 `desktop-study/native_integer_probe.*`。
- **JPEG 去重**：在断点候选通过验证后建立偏移集合；只有候选成功加入结果才加入集合，避免每个签名反复遍历全部候选。相同内容但偏移不同仍分别保留，失败签名仍按原逻辑计数，候选/读取预算、取消、源检查和断点写入频率保持原样。集合额外空间与候选数成正比。

本轮证据均位于 `artifacts/optimization-20261023/`，下文使用相对该目录的路径。基准文件保存环境、样本及源码哈希，已存在的输出不会覆盖。

## 性能与内存

同一台 Windows 11 build 26300、Python 3.13.2、PySide6/Qt 6.8.3。前后使用相同输入，每个时间基准各运行三次，表中为中位数。候选测试使用真实 `RecoveryWindow` 的模型和代理，Qt 离屏运行；载入时间包含缓存构建及名称排序。性能测量期间未并行运行其他项目基准或回归。

| 候选表操作 | 优化前 | 优化后 |
| --- | ---: | ---: |
| 1,000 条载入及名称排序 | 0.0462 秒 | 0.0298 秒 |
| 10,000 条载入及名称排序 | 0.5026 秒 | 0.3768 秒 |
| 100,000 条载入及名称排序 | 7.5839 秒 | 4.9746 秒 |
| 100,000 条文本与类型筛选 | 2.0316 秒 | 1.7564 秒 |
| 100,000 条中选择可见结果 | 0.2272 秒 | 0.2020 秒 |
| 100,000 条清空选择 | 0.1619 秒 | 0.1173 秒 |
| 100,000 条中勾选并取消 100 行 | 0.0040 秒 | 0.0036 秒 |
| 10,000 条混合 Unicode 名称载入及排序 | 1.2844 秒 | 1.1433 秒 |

默认数据使用中文目录、递减 ASCII 文件名及四类扩展名；筛选后可见项为四分之一。Unicode 数据另加中文、emoji、私用区字符和德语/土耳其语大小写样本。10 万条载入排序减少约 **34.4%**，Unicode 样本减少约 **11.0%**；仍有约 5 秒的界面线程工作，不能声称大列表已无停顿。筛选和选择不是本轮直接修改的路径，其小幅变化可能包含内存布局及测量波动。证据为 `candidates-before.json`、`candidates-after.json`、`unicode-before.json`、`unicode-after.json`。

独立进程使用 `tracemalloc`，输入和 Qt 预热在开始跟踪前完成，每版测量一次：

| 100,000 条模型 Python 分配 | 优化前 | 优化后 |
| --- | ---: | ---: |
| reset 后保留 | 109,818,556 字节（104.73 MiB） | 69,884,470 字节（66.65 MiB） |
| reset 峰值 | 109,819,361 字节 | 69,886,512 字节 |
| 清空后仍保留 | 7,690,080 字节 | 7,690,080 字节 |

模型保留分配减少 **38.09 MiB（36.4%）**。这些数值排除输入候选、Qt 原生分配、代理排序及进程 RSS，不代表整进程峰值；清空后也不是零分配。证据为 `memory-before.json`、`memory-after.json`。

JPEG 基准在合成 NTFS 镜像中交替设置已占用和空闲的 512 字节簇，每个空闲簇放置一张有效 JPEG。只替换位图后端，保留真实解析和扫描；基线与新版每轮交替执行。完整候选字典、摘要结果一致，运行前后源 SHA-256 不变。

| JPEG 候选数 | 优化前 | 优化后 | 耗时减少 |
| --- | ---: | ---: | ---: |
| 1,000 | 0.05233 秒 | 0.03210 秒 | 38.7% |
| 5,000 | 0.64376 秒 | 0.14367 秒 | 77.7% |

JPEG 工具从指定 Git 提交内存加载旧版完整模块，与当前版本共享依赖；没有覆盖工作区源文件。上述计时不含断点写盘、物理设备和完整恢复流程，不能推导为整个磁盘恢复提速 77.7%。正式结果为 `core-study/jpeg-final.json`。

准备好开发依赖后，在项目根目录使用新的输出文件：

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_candidates.py --output artifacts/candidates-new.json
.\.venv\Scripts\python.exe -B tools/benchmark_candidates.py --output artifacts/unicode-new.json --counts 10000 --unicode-names
.\.venv\Scripts\python.exe -B tools/benchmark_candidate_memory.py --output artifacts/memory-new.json
.\.venv\Scripts\python.exe -B tools/benchmark_jpeg_scan.py --output artifacts/jpeg-new.json --counts 1000 5000 --repeats 3 --baseline 69f4718342c8b001ebea4057012180fa83f975ac
```

候选表基线需要在独立基线检出中使用相同工具、输入和依赖；内存测量每次单独启动进程。不同日期或机器负载的结果不可直接当作本轮前后对照。

## 回归与真实引擎验收

新增 9 个测试方法，总数从 393 增至 402，并扩展已有重置和 UI 采集用例。覆盖整个 `src/`，没有排除难测文件。Windows 为 Python 3.13.2；Linux 为临时 Debian 12 容器、Python 3.11.2。两者均使用 PySide6 6.8.3、coverage 7.16.1，Qt 离屏运行。

| 项目 | Windows 最终运行 | Linux 最终运行 |
| --- | ---: | ---: |
| 方法总数 | 402 | 402 |
| 通过 / 失败 / 错误 / 跳过 | 400 / 0 / 0 / 2 | 382 / 0 / 0 / 20 |
| 参数子用例（不重复计入方法数） | 3,864 | 3,850 |
| 行覆盖率 | 90.87% | 88.25% |
| 分支覆盖率 | 82.81% | 80.77% |
| 行 / 分支门槛 | 88% / 78%，通过 | 85% / 75%，通过 |

Windows 两项跳过为 `test_destination_symlink_is_not_reused` 和 `test_file_and_directory_symlinks_are_rejected`，当前非管理员进程没有符号链接权限。报告保留 `status: incomplete`，不能描述为无跳过验收。正式报告在 `windows-final2/`，复现命令如下；复跑时使用新的目录：

```powershell
.\.venv\Scripts\python.exe -B tools/run_automated_tests.py --output artifacts/optimization-20261023/windows-new --min-lines 88 --min-branches 78
```

Linux 的 20 项跳过均为 Windows 身份接口、提权、PowerShell、ACL 和进程树专用测试，符号链接两项实际通过。两平台逐项合并，402 个测试方法至少在一个平台通过，但各平台跳过仍保留。Linux 完整报告在 `linux-final/`，执行脚本为 `run_linux_https.sh`：使用已有 `node:20` 镜像、只读仓库挂载和独立可写证据目录，依赖仅安装在自动清理的容器内，Python wheel 使用本地缓存与哈希校验。首次 Debian HTTP 下载因 502/连接错误退出，日志保存在 `linux-run.log`；改用同一官方源的 HTTPS 后安装和测试通过，日志为 `linux-https.log`。没有改变宿主系统或忽略安装错误。未执行远端 GitHub Actions，不能把本地结果描述为远端四组合矩阵通过。

首轮 `windows-final/` 有一项 UI 采集测试超过 10 秒等待上限。逐次包装真实 `read_chunk` 诊断发现：32 KiB 夹具以 512 字节块续采，需启动 63 次子进程；56 次成功读累计 9.669 秒，第 57 次被失败清理取消，没有单次挂起证据。现将该 UI 夹具改为 4 KiB 块，保留真实 reader、10 秒上限及逐字节核验，并补充初始 good/pending 和完成 good/pending/bad 字节断言。7 次真实读取累计 0.982 秒，用例总计 1.372 秒。最小 512 字节块、短读、坏扇区和边界仍由核心回归覆盖。失败与前后诊断保存在 `windows-final/` 和 `desktop-study/acquisition_timing*`，没有延长超时或删除断言；业务采集代码未改。

原生流程使用 TSK 4.15.0 及已有冻结镜像，独立原件清单仅提供给验证器。NTFS、exFAT 窗口均核验实际 DPR 为 1.0，内容/路径、文本和图片预览、控件可达、保存、重开及取消通过；另人工查看了 exFAT 文本预览截图。

| 场景 | 结果 | 证据 |
| --- | --- | --- |
| NTFS 直接删除 | 内容 4/4，路径 4/4 | `ntfs-native/desktop-acceptance.json` |
| exFAT 直接删除 | 内容 26/26，路径 26/26 | `exfat-native/desktop-acceptance.json` |
| JPEG 两段重组与续接 | 独立原件 28,181 字节精确匹配 1/1，原路径未知计 0；取消续扫、元数据复用、预览导出、采集与重开通过，源摘要未变 | `extended-native/extended-acceptance.json` |

`final-summary.json` 保存双平台逐项合并结果、原生验收与本轮文件 SHA-256，并核对最终模型/JPEG 源码与基准哈希一致。性能、内存和原生验收完成后，业务源码未再改变；随后只调整 UI 测试夹具并重新运行双平台全套。

## 交付与后续边界

源码、相关回归、三项基准工具及说明已更新。现有 `ShiHui-0.3.0rc2-windows-x64` 便携包没有重新打包，不包含本轮及上一轮源码优化，也没有发布新的 GitHub Release。

研究还观察到：大量短空闲区间的完整断点 JSON 写入与 `fsync` 成本较高。改变保存频率会影响断电后的可续接进度，本轮保持现有语义，尚未优化这部分。记录见 `core-study/journal-study.json`，不能把去重基准当作已消除断点开销。

专用物理介质仍按用户要求暂缓；真实坏盘、TRIM、拔盘/掉电、真实 UAC 安全桌面和不同硬件拓扑未由本轮镜像测试覆盖。其余范围继续见[自动测试矩阵](../test-matrix.md)，未声称所有输入和硬件场景均已验证。
