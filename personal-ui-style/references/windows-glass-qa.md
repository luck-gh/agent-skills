# Windows 毛玻璃 QA manifest

项目已采用 [QA manifest 格式](qa-manifest.schema.json) 时,在本 Skill 目录运行[校验工具](../scripts/qa_manifest.py).真实窗口证据保存在目标项目约定的位置.

运行 `python -X utf8 -B scripts/qa_manifest.py validate <manifest.json>`,用退出码判断清单是否通过.工具只读取指定的清单文件.离线通过表明字段及关联符合约定,画面,句柄和遮挡关系仍需对照实际证据.

使用 `python -X utf8 -B scripts/qa_manifest.py hash-source <snapshot-root>` 计算稳定源码快照的哈希.该操作读取完整快照,拒绝链接和特殊文件.产物或源码变化后使用新的运行标识,分别保存各次证据.

按 [Windows 原生毛玻璃](windows-glass.md)完成实窗用例.在清单中,动态变化关联录制或时间及哈希均不同的多帧,所有者生命周期另附运行时 trace.核对证据身份,哈希和运行标识.超时记为失败,结果未知记为未完成,重测单独记录.
