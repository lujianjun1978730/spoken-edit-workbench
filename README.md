# 中文口播剪辑工作台（spoken-edit-workbench）

一个原创的中文 AI 技能：让 AI 助手专业地剪辑中文口播——逐字稿体检、划掉重录句、审定稿、按审定稿剪原声、压缩停顿、生成对齐字幕。

An original AI skill (Chinese edition) that lets an AI assistant edit Chinese spoken-word recordings professionally: transcript checkup, duplicate-take removal, review draft, cutting the original voice to the approved draft, pause compression, and time-aligned subtitles.

![封面图](images/封面图.png)

## 功能 / Features

| 能力 / Capability | 说明 / Description |
| --- | --- |
| 体检 `check` | 统计语速、口头禅、超长句，检测疑似重录句对与时间重叠/倒序 / Speech rate, filler words, long sentences, suspected duplicate takes, timing issues |
| 计划 `plan` | 划掉重录句（自动或手动）、压缩停顿，输出剪辑计划 JSON、审定稿与新时间线字幕 / Drop duplicate takes, compress pauses, emit plan JSON, review draft and re-aligned subtitles |
| 剪辑 `cut` | 按计划切除拼接原声（音频/视频），可选烧录字幕，剪后用 ffprobe 校验时长 / Cut and join the original voice (audio/video), optional subtitle burn-in, ffprobe duration verification |
| 演示 `demo` | 一键生成模拟口播并跑通体检→计划→剪辑全流程 / One-click demo material and full pipeline run |

![剪辑效果](images/示意图-剪辑效果.png)

## 使用流程 / Workflow

![使用流程](images/示意图-使用流程.png)

拿到口播素材与逐字稿 → `check` 体检 → 划掉重录句 → 审定稿确认 → `plan` 生成剪辑计划 → `cut` 剪原声调停顿 → 字幕对齐 → 校验时长交付。

Get the recording and transcript → `check` → drop duplicate takes → confirm the review draft → `plan` → `cut` with pause compression → aligned subtitles → verify duration and deliver.

## 安装说明 / Installation

**智能体一键安装 / Agent install**：把本仓库地址发给 Muse（或其他智能体），它会按仓库根目录 `AGENT-INSTALL.md` 与 `skill.json` 自动完成安装。Send this repository URL to Muse (or another agent) and it installs automatically following `AGENT-INSTALL.md` and `skill.json`.

### 方式一：作为 Muse 技能安装（推荐）/ Option 1: Install as a Muse skill (recommended)

1. 下载本仓库（Code → Download ZIP），解压得到 `spoken-edit-workbench` 文件夹。
2. 把整个文件夹放到 Muse 的自定义技能目录：`~/workspace/custom-skills/spoken-edit-workbench/`。
3. 确认文件夹里有 `SKILL.md`（技能主文件）。Muse 会自动发现这个技能。
4. 在对话里把口播素材与逐字稿发给 Muse，用中文说清想要的结果，例如「帮我看看逐字稿哪里有重录的句子」「按审定稿剪这段口播并加字幕」，Muse 会先给审定稿确认，再剪辑交付。

1. Download this repository (Code → Download ZIP) and unzip it to get the `spoken-edit-workbench` folder.
2. Place the whole folder in Muse's custom-skills directory: `~/workspace/custom-skills/spoken-edit-workbench/`.
3. Make sure `SKILL.md` (the skill entry file) is present. Muse discovers the skill automatically.
4. Send Muse your recording and transcript in chat and describe the result you want; Muse shows a review draft for confirmation before cutting.

### 方式二：直接运行工具脚本 / Option 2: Run the tool script directly

需要 Python 3.9+ 与 ffmpeg（脚本仅用 Python 标准库，无第三方依赖）/ Requires Python 3.9+ and ffmpeg (standard library only, no third-party packages):

```bash
python3 scripts/spoken_edit.py demo --outdir demo-output
python3 scripts/spoken_edit.py check templates/示例逐字稿.json
python3 scripts/spoken_edit.py plan templates/示例逐字稿.json --auto-dedupe --outdir out/
python3 scripts/spoken_edit.py cut 口播.wav out/示例逐字稿_剪辑计划.json -o 口播_剪辑后.wav
python3 scripts/test_spoken_edit.py   # 自测，全部通过即环境正常 / self-test; all passing means the setup works
```

逐字稿可用任何语音识别工具得到（SRT / JSON 格式均可），可选示例：`whisper 口播.wav --language zh --output_format srt`。
Transcripts can come from any speech-recognition tool (SRT or JSON), e.g. `whisper 口播.wav --language zh --output_format srt`.

详细中文说明见 `使用说明.txt`；实测记录见 `测试记录.md`。
See `使用说明.txt` for the full Chinese guide and `测试记录.md` for the test record.

## 约定 / Conventions

- 先审稿后剪，审定稿确认后才动手 / Review first: confirm the draft before cutting
- 全程保留原声，只切除拼接不变声 / The original voice is preserved; cuts and joins only
- 输出一律另存新文件，不覆盖原素材 / Always save to a new file; never overwrite the original
- 字幕按剪辑后新时间线对齐，单条不超 18 字 / Subtitles follow the new timeline, max 18 characters each
- 剪后校验实际时长与计划预计时长差 < 0.5 秒 / Verify actual vs planned duration within 0.5 s

## 结构 / Layout

```
SKILL.md                      技能主文件 / skill entry file
使用说明.txt                  中文使用说明 / Chinese user guide
测试记录.md                   实测记录 / test record
scripts/spoken_edit.py        核心工具 / core tool
scripts/test_spoken_edit.py   自测脚本 / self-test script
references/                   剪辑规范、逐字稿格式说明 / editing guide & transcript formats
templates/                    示例逐字稿 JSON/SRT / sample transcripts
examples/                     演示成品 / demo outputs
images/                       封面图与示意图 / cover & diagrams
```

本仓库为 AI 原创技能，代码与文案均为原创编写。
This repository is an original AI-authored skill; all code and copy are original work.
