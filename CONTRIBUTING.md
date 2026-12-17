# 贡献指南

欢迎改进已有 Skill,也欢迎投稿你自己创建的 Skill.你可以先提 Issue 讨论,或直接向 `luck-gh/agent-skills` 的 `main` 提 Pull Request.

## 用 Agent 准备投稿

已安装 [new-skills](new-skills/README.md) 时,可以告诉 Agent “加入贡献模式”.它会按需引导安装 GitHub CLI 和登录 GitHub.投稿前先审查你选定的 Skill,确认公开范围后自动提 PR.只看预览或更新公开 Skill 无需登录.

也可以直接用下面的请求预览,替换其中的名称和路径即可.

```text
请用 new-skills 预览我对 <已有 Skill> 的改进.对照公开版本,只选本次修改,检查隐私和兼容性.列出文件差异和测试结果,不要上传.
```

```text
请用 new-skills 检查我新建的 <Skill 目录> 是否适合公开.检查能否独立使用,给我看拟公开文件,使用示例和验证结果.由我决定是否投稿.
```

也可以手工从自己的公开 fork 新建分支并提 PR.无论使用哪种方式,推到公开 fork 时内容和提交身份就已经公开.关闭 PR 无法保证已公开内容被清除.请在上传前确认你有权分享这些内容,并检查敏感信息和第三方许可.

## 一次提交一个 Skill

- 只修改一个顶层 Skill 目录.新建时使用小写字母,数字和单连字符命名,`SKILL.md` 的 `name` 与目录名一致,并填写能说明适用场景的 `description`.
- 包内提供 `README.md`,包括安装,用法,真实可复现的示例,依赖和限制.所需脚本和资源放在包内,从 `SKILL.md` 直接链接公开脚本及参考说明.不依赖其他 Skill 或个人目录.
- 包内路径写成相对路径.本机路径和环境参数留在该 Skill 忽略的 `settings.json` 中,只提交使用占位符的 `settings.example.json` 和 `.gitignore`.不提交环境文件,凭据,客户资料,日志,缓存或链接.用合成数据复现问题,按[隐私检查](new-skills/references/validation-contract.md#privacy)核对测试,附图及 PR 说明.有第三方材料时注明来源和许可.
- 在 PR 正文说明使用场景,行为变化,测试输入及预期和实际结果,未验证项和依赖变化.新增 Skill 请说明与现有能力的区别.版本号,更新日志,全库指南和发布清单由维护者采纳后统一处理.仓库文档建议请单独提 PR.

## 提交前和收到 PR 后的检查

用可信的 [new-skills 校验工具](new-skills/references/validation-contract.md) 检查最终提交的包.把占位符换成实际路径.涉及行为变化时,运行相关测试,至少验证一个目标场景和一个不应触发或应报错的场景.不要运行来源不明或会影响真实用户资料的脚本.

```text
python -I -X utf8 -B <可信的new-skills>/scripts/validate_skill.py --json <Skill目录>
python -I -X utf8 -B <可信的new-skills>/scripts/check_content_style.py --json <Skill目录>
```

公开仓库的 PR 工作流检查变更范围,目录和元数据,资源引用,Python 语法,内容风格与疑似凭据.检查使用目标分支的工具,不运行投稿中的代码和测试.首次贡献的工作流可能需要维护者批准.自动检查不能判断所有隐私,版权或实际行为问题.

PR 作为候选补丁由维护者人工评估.维护者可以请求修改,拒绝或调整后纳入后续版本.采纳后会说明版本和贡献者并关闭 PR,不保证直接合并 PR 分支.
