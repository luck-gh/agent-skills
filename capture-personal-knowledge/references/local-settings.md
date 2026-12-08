# Capture local settings

知识任务选择 `note` 且没有显式完整 `collections` 时,读取笔记配置.归档任务没有显式完整 `archive_roots` 时,读取归档配置.`memory`,`no-save` 和纯复盘不读取 settings.用户明确要求审查或更新配置时可处理该文件,不据此读取库内内容.

## Location and schema

从当前 `SKILL.md` 所在的 physical skill dir 读取同级 `settings.json`.不得读取环境变量来改变位置或搜索其他目录.[settings.example.json](../settings.example.json) 只说明字段结构,不提供机器默认值.顶层允许 `collections` 和 `archive_roots`;本机配置可同时包含两者,当轮显式输入只需包含对应分支的完整 object.笔记分支要求 collections,归档分支要求 archive_roots,缺失时不得回退到其他类别或安装目录.每个 collection 精确为:

```json
{
  "id": "opaque-collection-id",
  "root": "local absolute directory",
  "scope": {"include": ["root/relative/scope"], "exclude": []},
  "format_profile": "plain-v1"
}
```

- `collections` 至少 1 项,最多 64 项.
- `id` 是本机非敏感逻辑 ID,忽略大小写后唯一.
- `root` 必须是当前存在,可读,可遍历且非 symlink/reparse 的绝对目录;不得自动创建.
- `include` 至少 1 项.`include` 与 `exclude` 都使用唯一的 root-relative POSIX 目录路径,且物理目录必须已存在并留在 canonical root 内.
- `format_profile` 只允许 `plain-v1` 或 `yaml-frontmatter-v1`.
- 不允许 unknown 字段,凭据,敏感正文,运行时状态,确认,批准或动作授权.

读取成功后,把配置通过 stdin 交给 `scripts/validate_collections.py --json`;只有返回 `ok` 才能作为 note 路由候选.同时存在 archive_roots 时只检查其结构,不探测归档目录.随后每次真实 collection I/O 仍执行 `preflight_collection`,归档根不扩大笔记 include.

## 资料与工具配置

```json
{
  "archive_roots": {
    "materials": "<absolute-existing-materials-directory>",
    "tools": "<absolute-existing-tools-directory>"
  }
}
```

- materials 用于原始资料,板卡资料和数据包;tools 用于安装包及工具发行包.两者必须是不同目录,不是软件实际安装目录.
- 两个字段均为本机绝对目录路径.保留现有分类,不在通用规则或测试中硬编码个人路径.
- 把仅含 archive_roots 的 object 通过 stdin 交给 `scripts/validate_archive_roots.py --json --kind materials` 或 `--kind tools`,只检查所选根的实际可用性.不传 kind 可在配置维护时检查两者.
- 失败时报告对应位置缺失或不可用,不搜索替代盘符或自动创建根目录.校验通过后仍按本轮授权处理具体子目录和文件.

## Missing or invalid settings

文件缺失,JSON 损坏,字段缺失,unknown 字段或路径不可用时,只询问当前分支的完整配置或失效项.Example 只能用于展示结构,不得自动复制为 settings.不得搜索旧 profile,其他 skill settings,环境中的其他路径或历史副本.当轮显式 object 可直接用于当前分支,不要求先持久化.

只有用户明确要求保存或更新本机配置时才写入,先验证实际涉及分支的完整真实值.不得创建空文件,占位文件或自动从 example 初始化.从当前 `SKILL.md` 精确确定同级目标;新建不覆盖已有文件,已有配置相同视为幂等.明确获准更新时保留未涉及的笔记范围与其他已知字段,写前回读比对原内容,发生并发变化时停止;写后回读并运行对应分支校验.未授权更新时不合并或覆盖.

Settings 只提供候选位置,不存放文件清单,哈希,凭据或动作授权,也不授权读取库内内容,安装软件,复制原包,删除文件或执行 Git 写入.
