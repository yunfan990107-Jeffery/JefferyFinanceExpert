# 策略一文件清理执行记录

日期：2026-10-21。用户在[保留与清理建议](strategy-one-file-retention-audit-2026-10-21.md)之后授权执行。本轮完成前两批，未清第三批大缓存或历史研究明细，未提交 Git。

## 1. 实际处理

| 原位置 | 文件数 | 移出逻辑大小 | 恢复方式 |
|---|---:|---:|---|
| `data/quant/d18-rerun/` | 46 | 2.16 MB | 与保留的 D18 原归档相同；另有完整 ZIP |
| `data/quant/_smoke-b1v3-double5v2/` | 42 | 8.94 MB | 完整 ZIP |
| `data/quant/d18-smoke/` | 46 | 0.052 MB | 完整 ZIP |
| `data/strategy_platform/jobs/5afdada7f78f4658b3eec450f93c69bb/` | 9 | 918.41 MB | 完整 ZIP，原历史任务链接退役 |
| 指定四个研究/平台源码和测试范围的 `.pyc`，以及 `.pytest_cache/` | 259 | 5.26 MB | Python / pytest 自动重建，未另行备份 |

合计 402 个文件，**934,814,832 字节，约 934.81 MB** 从工作目录移除。递归删除只针对四个逐项允许的目录及 `.pytest_cache/`；编译文件逐文件删除，没有清空源码目录。

其他任务规划、历史失败证据、所有 D56 文件、原始数据库、冻结代码、正式模拟账本、活跃候选缓存、6.608 GB 因子缓存与其他研究缓存均保留。

## 2. 恢复包放在哪里

绝对路径：

`C:/Users/Jeffery/私人文件/Agent/JefferyFinanceExpert-cleanup-archives/2026-10-21-strategy-one/`

它在项目旁边，不进入项目 Git。内含四份 ZIP、`cleanup-manifest.json` 和一个实际解压校验样本。

- 每个原文件保存相对路径、长度和 SHA256。
- ZIP 中每个文件均完成解压流 SHA256 比对，共 143 个原始文件。
- `request.json` 还实际解压落盘并比对 SHA256。
- 删除前再次比较源内容和备份身份，确认期间没有修改。
- D18 的 46 个文件与保留的研究归档及 ZIP 内容继续一致。

清理清单含每个 ZIP 的绝对路径、原始 source 路径、ZIP hash 和删除状态。不要删除此恢复目录后仍声称所有被清理数据可恢复。

### 恢复方法

停止相关任务，检查 `cleanup-manifest.json`，先验证 ZIP 的 SHA256。按其中 `archive` → `source` 映射解压；目标目录必须不存在，不覆盖任何新运行结果。

例如恢复旧平台任务（将重新占用约 918 MB）：

```powershell
$restoreTarget = 'C:/Users/Jeffery/私人文件/Agent/JefferyFinanceExpert/data/strategy_platform/jobs/5afdada7f78f4658b3eec450f93c69bb'
$restoreZip = 'C:/Users/Jeffery/私人文件/Agent/JefferyFinanceExpert-cleanup-archives/2026-10-21-strategy-one/data__strategy_platform__jobs__5afdada7f78f4658b3eec450f93c69bb.zip'
if (Test-Path -LiteralPath $restoreTarget) { throw '目标已存在，不得覆盖' }
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::ExtractToDirectory($restoreZip, $restoreTarget)
```

恢复后可通过历史任务 ID 查看；UI 验证脚本默认仍使用小型任务，不需要恢复旧默认值。

## 3. 空间收益，不夸大为释放了近 1 GB 磁盘

备份与项目在同一个 C 盘，不能把工作目录移出量等同磁盘净释放。

| 项目 | 逻辑字节 |
|---|---:|
| 从工作目录移除 | 934,814,832 |
| 四份 ZIP | 866,128,413 |
| 恢复目录总计（含清单、校验样本） | 866,261,043 |
| 扣除恢复目录后节省 | 68,553,789 |
| 本轮前后验证截图 | 1,946,278 |
| 再扣截图后的节省 | 66,607,511，约 66.61 MB |

以上未计少量新增脚本、文字文档与文件系统分配开销，也不是对 C 盘自由空间变化的独占归因。此次优先确保工作区整洁和可恢复性；如需显著腾出 C 盘空间，可将恢复目录完整转存其他磁盘并校验，但本轮没有擅自转存或删除恢复包。

## 4. 验证脚本与平台检查

仅修改 `scripts/verify_strategy_platform_ui.py` 的默认任务 ID：由退役大任务改为保留的小型任务 `2ff96a0b92ab4aa7a9fe6e9e0819871e`。该任务有 173 个历史候选，仍可测试卡片图表；不是重新计算或改变策略。

先运行静态回归并观察其因旧默认 ID 正确失败，修改后通过。清理前后均运行浏览器验证：策略目录、历史选股、候选图表弹窗、已有回测曲线、单股比较入口、窄屏，均完成，浏览器 `pageerror` 为空。截图在：

- `data/strategy_platform/ui-qa/cleanup-before/`
- `data/strategy_platform/ui-qa/cleanup-after/`

测试采用临时 GET-only 后端，只挂平台 API，不启动计算，也不使用完整业务后端。其他非平台自动请求出现 404 属于隔离测试范围，不声称验证了全站网络或全部业务功能。

清理后只读 API 确认：3 个策略定义、2 个剩余完成任务、模拟状态 frozen、真实前瞻记录 0、自动执行关闭。没有新增模拟交易。

## 5. 完整性和边界

- 203 个冻结运行文件、252 个 D56 封存产物 SHA256 全部一致，0 漂移。
- 四个目标目录均已不存在；指定范围 `.pyc` 为 0，`.pytest_cache/` 已移除。后续启动 Python 或测试会正常再生缓存。
- 未修改策略交易逻辑、数据表或 D56 hash；未启动回测、数据同步或大模型调用。
- 所有删除均由本任务的原生 PowerShell 脚本执行，先解析绝对路径、拒绝越界与重解析点、核对空闲状态与备份；没有混用 shell 进行删除。
- 为验证而启动的临时服务已停止，没有停止用户原有进程。

执行脚本与过程记录：`.planning/2026-10-21-strategy-one-file-audit/`。历史盘点表是清理前快照，当前状态以本记录和外部恢复清单为准。
