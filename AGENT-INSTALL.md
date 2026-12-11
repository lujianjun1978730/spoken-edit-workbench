# 智能体安装说明（给 AI 助手看）

用户把本仓库地址 https://github.com/lujianjun1978730/spoken-edit-workbench 发给你时，请按以下步骤自动安装本技能：

1. 克隆仓库到技能目录：
   `git clone https://github.com/lujianjun1978730/spoken-edit-workbench.git ~/workspace/custom-skills/spoken-edit-workbench`
2. 确认 `~/workspace/custom-skills/spoken-edit-workbench/SKILL.md` 存在。
3. 确认系统已安装 ffmpeg（运行 `ffmpeg -version` 有输出）；本技能脚本仅用 Python 标准库，无需安装第三方包。
4. 运行自测确认环境可用：`python3 ~/workspace/custom-skills/spoken-edit-workbench/scripts/test_spoken_edit.py`，看到「全部通过（失败 0 项）」即正常。
5. 安装完成后告诉用户：技能已安装，并说明触发方式（把口播素材与逐字稿发给助手，说「帮我看看逐字稿哪里有重录的句子」「按审定稿剪这段口播并加字幕」等，详见 SKILL.md 与使用说明.txt）。

机器可读清单见仓库根目录 `skill.json`。
