# Installation and automatic check integration

系统级新安装或用户明确要求为现有安装接入自动检查时读取.安装须同时交付实体,发现入口,配置,更新基线和宿主触发入口.普通源码修订不改当前机器的全局指令,也不自动安装本轮未发布内容.

## Physical installation

- 运行安装器前,先检查全部目标实体,发现入口,已有 settings 和 CLI lock.安装器可能先清空同名目录,在 Agent 环境中自动确认,链接失败时还可能留下两份实体.遇到本地改动,异源同名,未知对象或既有记录损坏时停止并报告,不要以重装探测冲突.
- 默认公共安装使用 `skills@1.5.21 add <repository> --global --agent <agent-id> --skill <names...>`.先核对当前宿主的 CLI agent ID 和发现目录.同源一致的安装直接复用,只列出缺失项.仅全新安装且选集准确时用 `--skill "*"`.不用 `--all` 或 `--copy`.未找到准确 ID 时不擅自改用其他宿主或安装方式.实体位于 `~/.agents/skills`,usage root 按宿主确定;Codex 两者相同,其他宿主可能通过链接发现.安装后从真实路径核对,不能把链接入口当成实体.公共受管模式只接受来源为 `luck-gh/agent-skills` 的 version 3 CLI lock,其中 `skillPath` 为 `<name>/SKILL.md`.
- 用户指定其他 physical root,或来源不是上述公共仓库时,在该准确目录完整 clone 指定仓库,保留 `.git`,核对 Git 根精确等于 physical root,origin,当前分支和 upstream.不要下载 ZIP 或复制成无法更新的散目录.目标已有内容时检查归属,不覆盖或擅自初始化 Git.只为顶层实际 Skill 创建发现链接,不把根文档或 docs 注册为 Skill.更新复用 Git fast-forward 流程.
- 使用 [入口交接](junction-safety.md) 的冲突检查与授权边界.配置仅保存已验证的 physical_root 和 usage_root;两者相同不创建自链接.按 [设置合同](local-settings.md) 保留既有配置,不要把更新偏好塞入 settings.
- 确认 Python 与脚本可运行,公共安装升级时还需可用的 Node/npm,Git 和 validator 的已声明依赖.固定实际解释器路径,避免未来由不同 PATH 选择解释器.

## Initialize and verify

安装授权包含本轮更新初始化时,运行实体目录中的 `scripts/manage_updates.py check --force --json`.公共模式逐项核对来源和基线.设置了 `XDG_STATE_HOME` 时,安装器记录只读其下的 `skills/.skill-lock.json`,否则读 `~/.agents/.skill-lock.json`.安装器与宿主须使用相同的用户和状态目录.每个选中项的 current_hashes,manifest 内容哈希和持久化 installation_baselines 必须相等,且该项不在 blocked/unmanaged/retired 中.退出码为 0 也可能有阻断.

旧安装或首次接入失败时,先核对同一发布版本的文件清单与来源.若 Windows 上多个未改动的包同时缺少基线,核对检查器是否按相对 POSIX 路径字符串排序计算哈希.先保留原安装,本机配置和安装记录.需要替换检查器或重新安装时取得用户授权,只处理已确认的对象.使用已核实的版本重新执行强制检查.远端已变化或本机内容无法确认时保留阻断,不要把当前文件的哈希直接写成基线.验收未通过时报告缺口,不新增自动检查块.

Git 模式核对正确的 upstream 和干净工作树.被忽略的 settings 保留,配置文件不得使仓库持续 dirty.非 Git 自选目录报告不支持该更新方式,不要伪装为公共受管安装.

## Host instruction entry

只有宿主实际加载的指令才能触发检查.单独安装 `new-skills` 或只修改它的 description 不足以让普通 Skill 使用触发更新.将下面短块接入当前宿主的用户级指令,所有执行逻辑仍在本 Skill 中;其他 Skill 保持独立分发,无需引用兄弟目录.

安装提示词须明确授权新增/更新本安装的指令块,以及后续检查所需的网络请求/Git fetch 和用户状态写入.这不授权升级内容,也不授权覆盖其他指令.先读取目标,保留块外内容;已有同名块仅在路径与归属确认后原位更新.多个安装不能互相替换,发现归属冲突时报告.

Codex 按实际 `CODEX_HOME` 定位用户级配置,未设置时使用 `~/.codex`.按[官方 AGENTS.md 规则](https://developers.openai.com/codex/guides/agents-md)核对启动时生效的首个非空文件,先看 `AGENTS.override.md`,再看 `AGENTS.md`.不要写入被遮蔽的文件,也不要为本功能新建或启用空的 override.其他宿主先核验其官方用户级指令机制.没有该能力或用户不允许接入时,交付可用 Skill,明确自动检查未接入,仍可手动调用.

填入已核实的绝对路径和本次纳管的目录名列表 `<managed_skill_names>`.共享目录可能还有其他来源的 Skill,不要把整目录都纳入.安装范围或名称改变时,在授权内同步核对本块.按宿主 shell 正确引用路径,PowerShell 调用带引号的解释器需前置 `&`.不要保留占位符或把本机路径写回分发包.

```text
<!-- new-skills:update-check:start -->
仅在每轮首次使用 <physical_root> 下已纳管的 Skill (<managed_skill_names>) 前检查一次.核对实际实体路径和名单.其他来源,项目级 Skill 和源码维护不触发.用户明确只读,禁止联网或禁止状态写入时跳过并说明.
新会话首次使用时运行下方命令.同一会话同一安装仅在可确认 checked_at <= 当前时间 < next_check_at 时复用最近成功结果.没有可复用结果,时间不确定或已到期时,仍运行该命令.同一轮只由一个执行者检查.
"<python_executable>" -X utf8 -B "<physical_root>/new-skills/scripts/manage_updates.py" check --automatic --json
本安装已授权检查所需的网络请求/Git fetch 和用户级状态写入.成功缓存 24 小时.已知安装,配置或安装记录位置改变,或用户要求立即检查时,直接改用 check --force --json.仅检查不授权升级,不建后台任务.
busy 或失败时丢弃会话中的旧期限,本轮不重试,继续当前任务.若 notification 不是 none 或检查失败,读取 <physical_root>/new-skills/references/repository-updates.md 并按结果处理,完成任务后告知用户.
<!-- new-skills:update-check:end -->
```

## Acceptance

1. 从 usage entry 实际读取每个 SKILL.md,核对实体与入口,配置与来源,完成内容/平台校验.
2. 首次 `check --force` 成功且初始化证据完整;再次 `check --automatic` 返回 cached=true 与 next_check_at 的简短结果,不执行 Git,内容扫描,网络请求或状态写入.手动 `check` 仍可取得完整结果.
3. 回读目标文件,确认本安装仅一块,路径,名单和解释器准确.重启或新开会话核对实际加载.若 Codex CLI 提供 `codex debug prompt-input`,可在本机检查输入里是否有完整检查块和普通 Skill 入口.只报告核对结果,不要转发完整上下文.
4. 在新会话使用一个已安装的普通 Skill,观察它在业务工作前执行检查.同一轮再用其他已纳管 Skill 不重复检查.分别报告文件写入,宿主加载,实际调用三项证据.提示词可见或手工执行脚本只能证明对应环节.无法启动新会话时标注实际触发待验证.
5. 默认 24 小时指成功结果缓存:过期后的下一次使用会重新联网检查.宿主未运行或没有使用这批 Skills 时不会自行唤醒;这套接入不创建定时任务或后台进程.
