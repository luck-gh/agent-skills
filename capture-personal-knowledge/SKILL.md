---
name: capture-personal-knowledge
description: 整理个人笔记,资料和工具软件.从实施或聊天中提炼经验并选择笔记,记忆或不保存;按用户现有分类归档资料原包和软件安装包,校验副本并留下恢复说明.不用于软件安装,工程构建清理,自动备份系统或仅排版 Markdown.
---

# 沉淀个人知识与归档资料

把用户提供的一次性上下文提炼为可检索,可复用的经验.不要机械复制聊天或日志.把知识价值,source items,目标路由,隐私,目标,写入意图和所有写入状态保留在 Capture.

## 按整理对象分流

- 提炼经验,保存笔记或记忆:进入下面的知识路由.笔记范围沿用 `collections`,不因新增归档能力扩大读写范围.
- 整理资料,板卡原包,安装包或工具库:读取[文件归档](references/file-archiving.md)和[本地设置](references/local-settings.md),使用 `archive_roots.materials` 或 `archive_roots.tools`.不加载笔记候选协议,不将二进制文件交给笔记格式工具.
- 混合任务拆成两类操作,分别报告实际结果.用户只要求方案或检查时不写配置或移动文件;配置中的路径仅是位置候选,不代表清理授权.
- 只维护项目指定的 EXPERIENCE 文档,执行软件安装,清理工程构建产物或开发备份系统时,按对应任务处理,不因有“整理”字样读取整个个人库.

真实机器路径仅放在同级本机配置和用户授权的归档恢复说明中.可分发的规则,示例及测试不包含个人真实路径.归档原包与当前解压工作目录分别保留,不以原包覆盖用户修改.

## 知识路由

1. 只分析用户在当前请求中提供或明确授权使用的材料.提取结论,适用条件,证据,验证状态,潜在关联和不确定项.剔除一次性状态,重复片段和纯个人流水.
2. 在本地判断敏感性并先脱敏.不得把凭据,token,个人地址,个人绝对路径,附件原文或受限第三方内容放入候选请求,测试夹具,shell,argv 或日志.脱敏会破坏知识价值或目标不清时,先取得用户确认.
3. 明确选择且只选择一条路径:
   - `note`:需要持久笔记,collection 结构或 Markdown 候选时选择.只有此路径可以加载 collection 配置和调用 `$markdown-note-format`.
   - `memory`:需要写入真实 memory backend 时选择.不得加载 collection,settings 或 Markdown.只有当前存在真实 memory 工具且用户授权本次写入时才执行;否则只返回建议 payload 和 `unsupported` 或 `authorization_required`,不得声称已保存.
   - `no-save`:用户只要复盘,清单或不值得保存时选择.返回结论及不保存理由,不得加载 collection,settings,Markdown 或 memory 工具.
4. 不把复盘自动升级为持久化.记录或生成笔记的请求启动 Note 流程,先确认笔记计划再生成正文.只要求复盘,预览或 `no-save` 时不写入;覆盖,迁移,拆分,修复等操作必须有明确的用户意图.

## Note 路径

只有选择 `note` 后才执行以下流程:

1. 当轮显式提供的完整 `collections` object 始终优先.未提供时才从当前 physical skill dir 读取与 `SKILL.md` 同级的 `settings.json`.把配置通过 stdin 交给 [collection validator](scripts/validate_collections.py) 的 `--json` 模式完成结构与笔记路径校验;其中可同时存在归档配置,笔记分支不探测归档目录.缺失,损坏,字段不完整或笔记路径不可用时按 [本地设置](references/local-settings.md) 只询问必要值,不得搜索其他位置.
2. 选择 collection,最小 scope,renderer/profile 和本次 operations.配置值只描述候选边界,不授权读取,搜索,建目录,写入或 Git 操作.不得猜路径,使用作者路径或读取 `.obsidian`,缓存和工作区文件.
3. 在获准的 collection 范围内按最小范围核对笔记库规则,导航,真实目标子目录和同级文件名,再拟定目录,编号,文件名和正文格式.优先复用合适的既有分类.用户已提供足够的规则,目标和同级命名证据时复用;缺少只读授权时先询问,不得猜目录或编号.每次 I/O 前执行下述预检,只访问当前 include 并排除所有 exclude.
4. 生成前一次给出笔记标题,大纲,目标目录及文件名,说明需要新建的目录和变更的导航.请用户确认内容范围和位置,确认后才生成完整候选.写入还须在用户已许可的范围内.批次可一起确认,同一份已明确确认的方案不重复询问;目标,主题范围或操作实质变化时只确认变化部分.
5. 缺少合适的已有目录时,可在笔记库规则允许且确有分类价值时提出新目录,说明父目录,命名编号,收录边界和所需概览.用户确认后,先预检既有父目录,再用宿主在已批准的范围内创建目录并复核,随后按笔记库规则维护导航.配置要求已存在的 root/include/exclude 不由本流程创建.若规则要求有多篇可独立复用的笔记,先按库规暂存单篇,成组后再建专题.
6. 完整读取 [Capture note plan 与候选绑定](references/capture-plan-contract.md).先完成选择和脱敏,再构造 canonical `capture-note-plan` v1,传入由 Capture 选择的显式 profile allowlist,交给 `$markdown-note-format` 生成候选并用 Capture 自有 adapter 校验.
7. 保留 create,migrate,split,repair 或 review 意图和 allowed transforms.Split 必须由 Capture 显式提交多个 operations/targets;不得让 Markdown 扩大操作集合.
8. [note-plan validator CLI](scripts/validate_note_plan.py) 只校验 request.按候选绑定契约用 Capture 的 `validate_response` 校验 response,传入同一份 request 和同一 profile allowlist.只读 review 到此交付候选或审查结论并结束.获准继续写入时,配对通过后再读取精确 update 目标并计算 `before_hash`,构造 Capture 本地 write plan.`write_plan_digest` 只用于执行器核对计划在构造后未被篡改,不是用户批准凭证.
9. 将已确认的计划与当轮写入意图绑定到允许的操作和精确目标.无需再次展示正文,digest 或逐项 operation ID.若计划包含用户未明确要求的覆盖,迁移,拆分或修复,停止并只询问缺失的动作意图.
10. 用 `src/transaction_executor.py` 的事务实现执行 create/update,并把构造阶段返回的 `write_plan_digest` 作为内部完整性值传入.每项副作用前重新做 write preflight.Create 使用原子 no-clobber 发布;update 没有宿主提供的真实原子 before-hash CAS 时返回 `unsupported`,不写入也不虚构成功.
11. 每项成功后重新读取精确目标,核对完整内容和 `after_hash`;再只读报告相关 Git 状态.默认不 commit,绝不自动 push.

### Collection 预检

- 每次读取或搜索前调用 `preflight_collection(collection)`.Root 与实际 include/exclude 必须已存在,是目录,可读且可遍历;缺失时返回 `configured_location_unavailable`,不得创建.
- 从 root 逐段 join scope,逐段 `lstat`,拒绝 symlink/reparse,确认 canonical identity 仍位于 canonical root.不得用目录枚举代替 metadata 检查.
- 每项副作用前调用 `preflight_collection(collection, write_scope=<target-parent>)`,重新检查 root,配置范围和实际目标父目录的路径类型,读权限与遍历权限,并检查实际目标父目录的写权限.无关 include/exclude 或仅用于遍历的祖先不要求可写.在逐段拒绝链接后,同时用解析后的 canonical root,include,exclude,目标父目录和完整目标核对实际范围;文本比较采用当前操作系统的大小写语义,不能仅凭文本允许判断或 root containment 接受目标,也不能让大小写或 Windows 短文件名别名绕过排除.一次结果不能复用到下一项;状态未知时 fail closed.

## 撤销与交付

归档任务使用[归档根目录校验器](scripts/validate_archive_roots.py)检查对应位置,检查结果不代表已移动文件或获准删除.归档交付列出实际归档位置,恢复说明位置,副本核验与每个获准清理项的结果;不把原始大小当作本地可回收空间.

用户撤销写入意图后立即停止新的 collection,文件,Git,配置,Markdown 或 memory I/O.只基于已取得且允许保留的脱敏状态报告停止结果.

交付时说明 route,候选总数,成功/冲突/跳过数量,证据状态和未决项.Note 路径默认报告实际目标和执行结果;内部 digest 与逐项 hash 仅在审计或排障需要时报告,不得要求用户批准.Memory 路径列出实际工具与授权结果;没有真实能力时明确说明未写入.No-save 路径只交付复盘和不保存理由.
