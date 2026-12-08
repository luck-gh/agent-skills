# UI 设计规范

已有工具的整体风格合适,想检查数据刷新或连续点击时的细节,可显式调用这个 Skill.例如保持窗口大小不变,看下载数量从 100 减至 9 时单位和速度栏是否移动.它也能指导新工具的布局和亮暗主题.

## 使用

从 [GitHub 仓库](https://github.com/luck-gh/agent-skills) 安装 `personal-ui-style`,接入宿主后用 `$personal-ui-style` 点名调用.只持有源码时也可在任务中给出 [SKILL.md](SKILL.md) 的实际路径.日常界面审查无需配置或额外依赖.

```text
使用 $personal-ui-style 只读审查下载页,沿用现有风格,检查包数回落和清零时单位与速度栏的位置,以及取消后重新下载时能否在原位操作.
```

排查字号不一致时,给出能触发差异的动作,例如先加载一行,再从中间插入相同内容,并说明启动入口和显示缩放比例.

审查带命令的手册时,可以指定一个完整任务,例如“用键盘填一个参数,复制并返回原命令,检查剪贴板和焦点”.命令工具栏,滚动目录和点选图解的验收见[网页手册与视觉选型](references/web-tasks.md).

提供目标页面,典型数据及显示范围.实现任务交付相应界面改动和已观察到的结果,审查任务指出可复现的问题和受影响的控件.窗口缩放与纯数据刷新分开观察,真实界面中的位置和可读性需在目标项目验证.

## 选择毛玻璃

例如,可以说“使用 $personal-ui-style 设计仪器采集页,读数表用实色,评估参数浮层是否适合毛玻璃”.若已选用 Windows 原生材质,也可以从同一入口追查“拖动窗口后,后景停止更新”.实现和实窗验收见 [Windows 原生毛玻璃](references/windows-glass.md).项目已有 QA manifest 时才需使用随包的 Python 标准库[验收工具](references/windows-glass-qa.md).

## 设计和替换 Logo

“使用我的 Logo”默认指 H∞ 隐藏 AI 版.浅底和深底可分别使用[黑色透明矢量稿](assets/h-infinity-ai.svg)和[白色透明矢量稿](assets/h-infinity-ai-reverse.svg).Windows 应用或网页标签页用[圆角框多尺寸 ICO](assets/HOWE_LOGO.ico).客户换标时,提供自己的原稿和目标项目.例如:

```text
使用 $personal-ui-style 将这个仪器工具换成我提供的客户 Logo,检查小图是否清楚,并核对打包后的 EXE,实际窗口和安装快捷方式.
```

从原稿生成哪些尺寸,如何在打包后或部署后验证,见 [Logo 设计规范](references/brand-icons.md).

要跟踪多个项目,在与 `SKILL.md` 同目录的 `settings.json` 登记品牌原稿路径,项目,使用位置和部署入口.真实清单只在本机保存,公开包提供[虚构示例](settings.example.json).以后可直接说“使用 $personal-ui-style 把新版 HOWE Logo 同步到已登记的 HOWE 项目,分别报告源文件,交付包和站点的结果”.

说明文本沿用仓库的 [Apache License 2.0](https://github.com/luck-gh/agent-skills/blob/main/LICENSE).HOWE 图标是个人品牌标识,可在客户项目的资源目录中替换为客户自己的 Logo.
