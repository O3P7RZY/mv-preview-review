[README.md](https://github.com/user-attachments/files/35686402/README.md)
# MV 预览台

从本地素材路径建立时间线，逐帧查看 AI 视频的新版。图层改动、素材路径和交接截图可以交给下一轮 Agent。

## 功能

- **从素材建立时间线**。选择本地视频、图片和音频，也可以用时间线 JSON 指定图层顺序、出场时间和字幕。
- **逐帧审片**。前进或退回一帧、输入时间或帧号跳转、指定入点与出点循环。独立视频支持固定和可变帧率的帧索引。
- **对比和调整画面**。修改字幕、替换图片、拖动图层、缩放、隐藏或还原。对已经合成的独立视频，可以添加字幕和图片叠加层。
- **跟进与交接**。监看本地输出目录，收到新版时可以自动载入。交接包含当前帧、修改记录、素材路径和可选截图。

## 启动

下载或克隆本仓库后，在 Windows 双击 `启动MV预览台.bat`。浏览器会打开本机预览台。需要 Python 3.10 或更新版本。独立视频的逐帧索引和自动读取音视频长度需要系统能找到 FFmpeg。Chrome 或 Edge 可预览常见的 H.264 MP4。

也可以在仓库目录用 PowerShell 启动。

```powershell
python -B .\mv_review.py serve --open
```

## 用自己的素材

1. 点 **新建工程**，选择素材文件夹，也可以粘贴路径。
2. 若要指定顺序，每行填一个文件路径。留空时按文件名顺序使用该文件夹顶层的图片和视频。填入音频路径可从开头铺配乐。需要精确的叠放和出场时间时，请让 Agent 用时间线 JSON 建工程。
3. 用 **← / →** 前进或退回一帧，配合 **Shift** 跳十帧。用 **跳转** 输入时间或帧号，例如 `F360`。用 **设入点 / 设出点** 循环检查一段。
4. 在右侧选中当前帧图层，可以改字、换图、拖动画面或输入位移，也可以隐藏、缩放和还原。**预览原始画面** 用于比较编辑前后。独立视频可以新增有起止时间的字幕和图片叠加层。要调整已经合成进画面里的内容，可打开带有相应图层的素材时间线。
5. 点 **监看文件夹** 选择 Agent 输出新片段的位置。打开 **跟随新版本**，稳定出现的新片段会自动载入。正在输入或拖动时，新版先在版本区提示。

## 预览音频

**音频 · 自动** 优先使用时间线指定的音轨或视频内嵌音轨。纯图片工程可以自动使用素材目录里唯一的音频文件或能明确识别的配乐。通过 **音频 → 选择本地音频文件** 可浏览或粘贴任意本地音频路径，也可以直接切换到 **静音**。设置随工程保存并出现在 Agent 的交接记录里。

手动音轨用于该工程的预览。审阅带项目起始时间的独立片段时，手动音轨按项目时间对齐。打开或播放预览时，播放器直接读取本地文件。

## 在对话里接着做

编辑修改会自动写入本机工程记录。点 **交接给 Agent → 保存并复制交接**，把提示粘贴到 Agent 对话。提示带上当前工程的 skill 路径和读取参数，可附当前帧截图和本轮重点。适合从当前画面接着审片，或让 Agent 按已保存的改动制作下一版。

Agent 用 `status` 读取状态，用 `watch` 等待编辑变化，用 `publish` 发布下一版时间线或视频片段。需要跨环境交接时，Agent 要能访问运行预览台的文件系统，或在它自己的环境中使用同一套可访问的数据和素材。

编辑历史按工程保存在 `data\review.sqlite3`。`data\assets` 保存选中的替换图片，`data\frames` 保存交接帧，`data\projects` 保存通用时间线。

### 让 Agent 自动发现 skill

在完整的预览台目录运行安装器，将 skill 注册到对应宿主。可以只选已经在用的宿主，也可以为所有支持的宿主一次安装。以下命令分别演示用户级安装和工作区安装。

```shell
python -B install_skill.py --host claude agy cursor dsh codex
python -B install_skill.py --host all --project .
```

| 宿主 | 用户级目录 | 工作区目录 |
| --- | --- | --- |
| Claude Code | `~/.claude/skills/` | `.claude/skills/` |
| Antigravity CLI（`agy`） | `~/.gemini/antigravity-cli/skills/` | `.agents/skills/` |
| Cursor | `~/.cursor/skills/` | `.cursor/skills/` |
| DeepSeek Harness（`dsh`） | `$DSH_HOME/skills/`，默认 `~/.dsh/skills/` | `.agents/skills/` |
| Codex | `~/.agents/skills/` | `.agents/skills/` |

`--project` 可替换为视频工程所在的工作区目录。已有 Git 工作区时，安装器使用仓库根目录。自定义宿主或自定义发现路径可以用 `--skills-dir` 指定其 skills 目录。给安装命令加 `--dry-run` 可以先查看目标路径。

### 如何触发

1. **从预览台发起**。将「交接给 Agent」生成的提示粘贴到对应的对话中。提示里的工程和数据路径会将 Agent 指向这次交接。
2. **从 Agent 发起**。安装后在相应工作区开启对话，可以说“用 mv-preview-review 读取刚才的交接，检查字幕是否挡住人物”。Claude Code 支持输入 `/mv-preview-review`，Codex 支持在提示中写 `$mv-preview-review`。在 Antigravity CLI 可以用 `/skills` 检查是否发现了 skill。
3. **直接读取 skill**。也可以把 [SKILL.md](mv-preview-review/SKILL.md) 的本地路径交给 Agent，让它按文件里的流程读取工程状态。

### 支持的平台与验证

预览台已在 Windows 上用 Edge 验证。Claude Code、Codex 和 DeepSeek Harness（`dsh`）已验证能发现并加载 skill。Antigravity CLI（`agy`）和 Cursor 已校验安装路径与通用交接流程。其他能读取 `SKILL.md`、运行 Python 并访问素材目录的本地 Agent，可使用自定义安装路径。

安装包遵循 [Agent Skills 规范](https://agentskills.io/specification)。宿主的发现规则见 [Claude Code](https://code.claude.com/docs/en/skills#choose-where-skills-load)、[Antigravity CLI](https://antigravity.google/docs/customization-discovery?tab=cli#where-antigravity-looks)、[Cursor](https://cursor.com/docs/skills#skill-directories) 和 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/skill/skill-filesystem/README.md#roots-and-priority)。
