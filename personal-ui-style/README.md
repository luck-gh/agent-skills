# UI 设计规范

用一个真实动作检验界面. 从首屏能否找到参数, 到数值刷新时单位是否移动, 再到操作失败后能否接着做.

**[打开离线示例 · 通道监控](assets/channel-monitor.html)**  ·  [给 Agent 的执行规则](SKILL.md)  ·  [按动作验收](references/task-checks.md)

下载 HTML 后用浏览器打开. 页面只用合成数据, 不联网, 不连接设备, 刷新即重置.

## 先试三件事

| 操作 | 观察 |
| --- | --- |
| 修改两行, 只选其中一行应用 | 查看待应用数与已选数, 比较草稿和设备确认值 |
| 勾选模拟超时再应用, 然后重试 | 失败行保留输入, 成功行单独完成, 重试后再清除差异 |
| 开始采集, 切换主题, 缩窄窗口 | 观察 `9.99 → 10.00` 时的小数点和单位, 在原位置找到停止 |

## 在自己的项目里使用

从 [GitHub 仓库](https://github.com/luck-gh/agent-skills)安装 `personal-ui-style` 后, 用 `$personal-ui-style` 点名调用. 也可以给出 [SKILL.md](SKILL.md) 的实际路径. 日常审查无需配置或额外依赖. 请提供目标页面, 典型数据和复现动作, 涉及字号时补充启动入口与显示缩放.

```text
使用 $personal-ui-style 只读审查下载页. 看包数从 100 减到 9 再清零时单位和速度栏是否移动, 取消后能否在原位重试.
```

```text
使用 $personal-ui-style 优化通道页. 保留当前主题和查询入口. 用同一组长短读数演示改前改后, 检查窄窗和部分失败.
```

只读审查列出可复现的问题与受影响的控件. 实现任务交付实际界面改动和验证范围. 离线样例可用来比较操作关系, 真机反馈和实际跨屏表现仍须在目标环境验证.

- **网页手册**. 用键盘展开长章节, 看滚动条出现时标题和箭头是否移动. 再试修改参数, 复制并回到原处. 见[网页手册与视觉选型](references/web-tasks.md).
- **字号与缩放**. 加载一行, 在中间插入相同内容, 比较已有行与新增行. 再分别从项目支持的入口打开同一窗口.
- **毛玻璃**. 读数区用实色, 评估参数浮层的透明度. 排查拖动后背景停滞见 [Windows 原生毛玻璃](references/windows-glass.md). 仅使用结构化 QA 清单时需要随包的 Python 标准库[验收工具](references/windows-glass-qa.md).

## 设计和替换 Logo

“使用我的 Logo”默认指 H∞ 隐藏 AI 版.浅底和深底可分别使用[黑色透明矢量稿](assets/h-infinity-ai.svg)和[白色透明矢量稿](assets/h-infinity-ai-reverse.svg).Windows 应用或网页标签页用[圆角框多尺寸 ICO](assets/HOWE_LOGO.ico).客户换标时,提供自己的原稿和目标项目.例如可以这样调用.

```text
使用 $personal-ui-style 将这个仪器工具换成我提供的客户 Logo,检查小图是否清楚,并核对打包后的 EXE,实际窗口和安装快捷方式.
```

从原稿生成哪些尺寸,如何在打包后或部署后验证,见 [Logo 设计规范](references/brand-icons.md).

要跟踪多个项目,在与 `SKILL.md` 同目录的 `settings.json` 登记品牌原稿路径,项目,使用位置和部署入口.真实清单只在本机保存,公开包提供[虚构示例](settings.example.json).以后可直接说“使用 $personal-ui-style 把新版 HOWE Logo 同步到已登记的 HOWE 项目,分别报告源文件,交付包和站点的结果”.

说明文本沿用仓库的 [Apache License 2.0](https://github.com/luck-gh/agent-skills/blob/main/LICENSE).HOWE 图标是个人品牌标识,可在客户项目的资源目录中替换为客户自己的 Logo.
