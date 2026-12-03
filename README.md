# MV 预览台

从本地素材路径建立时间线，逐帧查看 AI 视频的新版。图层改动、素材路径和交接截图可以交给下一轮 Agent。

## 功能

- **直接导入单个视频**。点顶部 **＋ 导入视频** 选择本地视频。可读取分辨率、帧率与时长来建立剪辑时间线，也可以把成片打开为独立审片工程。
- **自动识别工程文件夹时间线**。选择 AI 生成的工程文件夹时，自动校验 `mv_preview_timeline.json`、`timeline.json` 或 `.mv-preview/timeline.json`，导入完整的多轨时间线。普通素材文件夹可按文件顺序自动拼装。
- **逐帧审片**。前进或退回一帧、输入时间或帧号跳转、指定入点与出点循环。独立视频支持固定和可变帧率的帧索引。
- **对比和调整画面**。修改字幕、替换图片、拖动图层、缩放、隐藏或还原。对已经合成的独立视频，可以添加字幕和图片叠加层。
- **跟进与交接**。监看本地输出目录，收到新版时可以自动载入。交接包含当前帧、修改记录、素材路径和可选截图。
- **多 Agent 协作**。在预览台的 **协作** 面板查看镜头任务、负责人、阻塞和最新预览版本，直接领取、更新或交接任务。
- **音视频剪辑与成片导出**。切分、移动、循环音频，设置音量和淡入淡出，检测或手工标记拍点。预览中可插入或叠加视频，整条时间线可按目标码率渲染成 MP4、MOV 或 WebM。

## 启动

### Windows 便携版（x64）

1. 打开 [v0.1.0 Release](https://github.com/O3P7RZY/mv-preview-review/releases/tag/v0.1.0)，在 **Assets** 中找到 `MV-Preview-Windows-x64-v0.1.0.zip` 后下载。若附件列表暂时没有该文件，可按下文从源码启动。
2. 将整个 ZIP 解压到有写入权限的文件夹，双击解压目录里的 **启动MV预览台.bat**。支持 Windows 10 22H2 或 Windows 11 的 x64 电脑，包内已有 Python、Tcl/Tk 和 FFmpeg，无需另外安装。
3. 预览台会在默认浏览器打开。若没有自动打开，复制启动窗口里显示的 `http://127.0.0.1:端口/` 地址到浏览器。使用期间请保留启动窗口，关闭该窗口即可停止预览台。项目状态保存在解压目录的 `data` 文件夹中。

包内的 `licenses/ffmpeg/` 提供随附 FFmpeg 的许可证、源码和构建资料。

### 从源码启动

下载或克隆本仓库的 `main` 分支后，在 Windows 双击**仓库根目录**的 `启动MV预览台.bat`。需要 Python 3.10 或更新版本。预览台会在浏览器打开 `http://127.0.0.1:8878/`。

也可以在仓库根目录用 PowerShell 启动。

```powershell
python -B .\mv_review.py serve --open --port 8878
```

直接建剪辑工程、读取音视频时长、为独立成片建立精确帧索引、检测节拍和导出成片都需要 FFmpeg。导出会按 FFmpeg 版本选用滤镜图参数，新版（去掉了 `-filter_complex_script` 的版本，例如 9.0）也能正常导出。预览台先尝试 `MV_PREVIEW_FFMPEG` 指定的可执行文件，再检查 `PATH`，最后尝试当前 Python 环境中已安装的 `imageio_ffmpeg`。用 **浏览** 选择本地素材时需要 Python 的 Tkinter 和桌面环境。浏览窗口无法打开时，可直接粘贴路径。

## 直接导入视频

1. 点顶部栏的 **＋ 导入视频**（或在空工作台直接点 **＋ 导入视频**），通过 **浏览视频文件** 选择本地视频，也可直接粘贴完整路径。路径两端的引号会自动去除。
2. **工程名称**可留空，默认采用视频文件名。原始视频不会被移动或修改。
3. 选择打开方式后点 **导入并打开**。
   - **直接建剪辑工程**。读取视频分辨率、帧率和时长，把视频放到时间线底层。打开后可添加音频、检测节拍、切分片段、叠加字幕或图片并导出成片。
   - **独立视频逐帧审片**。打开成片，逐帧检查、叠加字幕或图片并交接给 Agent。要继续做时间线剪辑时，点 **用此视频建剪辑工程**。

导入入口接受 MP4、MOV、WebM、MKV、M4V 和 AVI 扩展名。能否在浏览器播放取决于容器和编码。如果素材能导入但无法播放，可先转为 H.264 视频和 AAC 音频的 MP4。

可在仓库根目录用命令行导入。默认模式为 `timeline`，加 `--mode standalone` 直接打开成片审阅。

```powershell
python -B .\mv_review.py create --video "E:\output\成片.mp4"
python -B .\mv_review.py create --video "E:\output\成片.mp4" --mode standalone
```

## 用自己的素材或 AI 工程文件夹

1. 点 **＋ 新建工程**，选择 AI 生成的工程文件夹或本地素材文件夹，也可以粘贴路径。
2. 预览台按 `mv_preview_timeline.json`、`timeline.json`、`.mv-preview/timeline.json` 的顺序查找可通过校验的时间线。识别成功后会显示时长、帧率、画幅与图层摘要。点 **创建并预览** 导入视频、图片、字幕、音轨和已设置的节拍。若想用同目录的素材重新组装，取消勾选 **使用此时间线文件**。
3. 对普通素材文件夹，可在 **素材顺序** 每行填一个路径。留空时按文件名顺序使用该文件夹顶层的图片和视频，图片默认停留 3 秒。手工列出音频文件可从开头铺配乐。
4. 用 **← / →** 前进或退回一帧，配合 **Shift** 跳十帧。用 **跳转** 输入时间或帧号，例如 `F360`。用 **设入点 / 设出点** 循环检查一段。
5. 在右侧选中当前帧图层，可以改字、换图、拖动画面或输入位移，也可以隐藏、缩放和还原。**预览原始画面** 用于比较编辑前后。独立视频可以新增有起止时间的字幕和图片叠加层。要调整已经合成进画面里的内容，可打开带有相应图层的素材时间线。
6. 点 **监看文件夹** 选择 Agent 输出新片段的位置。打开 **跟随新版本**，稳定出现的新片段会自动载入。正在输入或拖动时，新版先在版本区提示。

给 Agent 交付用的工程文件夹里可包含 `shots/`、`assets/`、`stems/` 等子目录。让 Agent 在根目录生成 `mv_preview_timeline.json`，并把图层的 `src` 写成相对工程根目录的路径，例如 `stems/配乐.wav`。即使时间线文件放在 `.mv-preview/` 下，素材路径仍以工程根目录为基准。完整示例和字段见[时间线格式](mv-preview-review/references/timeline.md)。

命令行同样可以自动导入目录内的时间线。加 `--no-auto-timeline` 可按素材重新建工程。

```powershell
python -B .\mv_review.py create --assets "D:\视频素材\我的工程"
python -B .\mv_review.py create --assets "D:\视频素材\我的工程" --no-auto-timeline
```

## 预览音频

**音频 · 自动** 会混合时间线上的音频片段与视频内嵌音轨。纯图片工程可以自动使用素材目录里唯一的音频文件或能明确识别的配乐。通过 **音频 → 以本地文件替换工程音轨** 可浏览或粘贴本地音频路径，也可以切换到 **静音**。时间线上的 **恢复时间线声音** 可直接切回工程音轨。设置随工程保存并出现在 Agent 的交接记录里，也会用于时间线导出。

手动音轨用于该工程的预览。审阅带项目起始时间的独立片段时，手动音轨按项目时间对齐。打开或播放预览时，播放器直接读取本地文件。

## 打开剪辑时间线

用 **直接建剪辑工程** 导入单个视频，或用 **＋ 新建工程** 导入多轨时间线。已在预览台打开独立成片时，可点 **用此视频建剪辑工程 → 建立工程**，以当前视频作为底层。

## 音频剪辑

1. 点 **＋ 音频**，浏览或粘贴本地音频路径。设置 **放到（秒）** 后点 **加入时间线**，播放头当前的位置会作为默认值。
2. **拖动片段中间** 移动，拖动时会显示落点和时间，靠近视口边缘时可以继续滚动时间线。音频可在两帧之间定位，也可叠放到其他片段上。默认关闭吸附，可按需要打开 **吸附片段边缘** 或 **吸附拍点**，拖动时按住 **Alt** 可暂时解除吸附。
3. **拖动片段左右边缘** 修剪起点或终点，也可以在源素材或已设循环的范围内把裁掉的部分拉回来。拖动标尺可移动播放头。要切开选中片段，把播放头移到内部，再点 **切分**。
4. 在片段设置中调整 **素材入点（秒）**、**总长度（秒）** 和 **音量（%）**。填入 **淡入（秒）**、**淡出（秒）** 可为整个片段设置起止渐变。点 **应用片段调整** 保存。
5. 要循环一段声音，用 **素材入点（秒）** 选定声音起点，再设置 **播放次数**、**单次循环（秒）** 和 **总长度（秒）**。例如要把一段 2 秒的声音连续播 3 次，可填播放次数 3、单次循环 2 秒、总长度 6 秒，再点 **应用片段调整**。淡入淡出作用于整段循环的开头和结尾。

### 时间线快捷键

| 快捷键 | 操作 |
| --- | --- |
| `Ctrl+C` / `Ctrl+X` | 复制或剪切选中的音频、视频片段 |
| `Ctrl+V` | 在当前工程的播放头位置粘贴 |
| `Delete` | 移除选中的片段 |
| `Ctrl+Z` | 撤销上一次时间线编辑 |
| `Ctrl+Y` / `Ctrl+Shift+Z` | 重做已撤销的时间线编辑 |
| `Home` / `End` | 跳到片头或片尾 |
| `[` / `]` | 把选中片段的开头或结尾对齐到播放头（对歌词轴最方便） |

进入可编辑时间线后可以使用这些快捷键。输入字幕、填写数值或编辑协作备注时，快捷键照常作用于输入框。撤销和重做也可以通过时间线工具栏的按钮操作，历史记录限当前工程和标签页，在本次预览服务运行期间有效。

## 节拍卡点

1. 选中时间线上的音频或带声音的视频，查看波形，点 **检测节拍** 估算 BPM 和首拍。检测结果只设置拍点网格，不会改动手工标记的拍点。快歌或慢歌可能被测成一半或两倍速度，点 **×2** 或 **÷2** 即可纠正，首拍不变。根据试听校正 **BPM** 与 **首拍（秒）**，再点 **应用拍点**。已知节奏时也可直接填入这两项。
2. 用 **上一拍 / 下一拍** 逐拍检查。将播放头移到想要的帧，点 **标记此帧** 创建手工拍点，回到同一帧再点可移除。
3. 勾选 **吸附拍点** 后，点击标尺定位或拖动音视频片段时会对齐附近拍点。可以先跳到目标拍，再在该位置切分片段或插入视频。

## 歌词与字幕

1. 在剪辑时间线点 **＋ 歌词/字幕**，浏览或粘贴 SRT / LRC 文件，也可以把字幕文件直接拖进窗口。每一句变成时间线最上方字幕轨里的一段文字，导出时烧进画面。
2. **导入方式** 默认替换之前导入的字幕，也可以追加或清除。**整体偏移（秒）** 用于整条字幕和音乐差一点的情况，例如音频开头多了一段静音。默认跳过只有方括号的标注行，例如 `[人声采样]`。
3. 对轴：拖动字幕段移动，拖两端修剪。播放到某句真正开始或结束的位置，选中该句按 **[** 或 **]**，开头或结尾就对齐到播放头，音频和视频片段也能这样修剪。
4. 改字：播放头放在这句里，在右侧 **当前帧图层** 修改文字。点导入窗口里的 **导出 SRT**，可把对好的字幕存成 SRT 交给别的软件。

## 拖入文件

打开剪辑时间线后，把视频、音频、图片或 SRT / LRC 拖进窗口即可加入。拖到时间线上会放在松手的位置，拖到其他地方会放在播放头。视频和图片依次往后排，音频都从同一位置开始。浏览器只交给预览台文件内容，所以拖入的文件会复制一份到数据目录的工程素材里，同一个文件重复拖入不会重复占用空间。没有打开剪辑工程时拖入视频，会自动建立剪辑工程。

## 插入视频

1. 把播放头移到目标位置，点 **＋ 视频**，浏览或粘贴本地视频路径。在 **放到（秒）** 复核或修改起点。
2. 在 **放置方式** 中选择 **插入并后移后续内容**，在指定位置切开跨过该点的片段，并把后续音视频、字幕和手工拍点按插入长度顺延。选择 **叠加在现有画面上**，则在视频占用的区间覆盖底层画面。
3. 点 **加入时间线** 后即可预览。选中新片段可调整起点、素材入点、长度和音量。新片段会与时间线一起导出。

## 导出成片

1. 确认预览台能找到 FFmpeg。在剪辑工程中点 **导出成片**，填入文件名或留空采用工程名称。
2. 在 **预设** 中选常用组合，例如「4K · 24 fps · MP4 · 60 Mbps」，或自己设 **分辨率**、**帧率**、**格式** 和 **视频码率（kbps）**。分辨率按短边计算，竖屏工程导出 1080p 是 1080×1920。格式可选 MP4（H.264/AAC）、MOV（H.264/AAC）或 WebM（VP9/Opus），码率范围为 100 至 120000。成片按 BT.709 色彩写入，播放器里颜色和预览一致。
3. 默认导出整条时间线。要导出一段，先在预览中用 **设入点 / 设出点** 标出范围，再在导出窗口勾选 **仅导出预览入点到出点**。
4. 点 **开始导出**。成片包含时间线中的视频、图片、字幕、音频和已保存的图层修改。导出中可点 **取消导出**，不会留下半截文件。完成后界面会显示文件路径，点 **打开所在文件夹** 可直接定位成片。同名成片会自动编号。

如果预览台安装在 Windows 的 `E:\output` 下，成片默认保存到 `E:\output`。其他安装位置默认使用数据目录的 `exports` 子目录，通常为仓库下的 `data/exports`。启动前设置 `MV_PREVIEW_EXPORT_DIR` 可指定其他输出目录。

## 多 Agent 共用工程进度

把同一个可写的视频工程目录交给参与分镜、字幕、混音或总剪的 Agent。目录根部的 `mv_project.json` 保存任务、镜头或时间段、负责人、依赖、状态、产物路径、备注和最新预览版本。

### 在预览台操作

1. 打开使用共享素材目录的预览工程，点击顶部 **协作**。面板打开时会定期刷新共享进度。首次使用可以从面板直接建立 `mv_project.json`。
2. 填写自己的 Agent 名称。**新建任务** 时可写明镜头或时间段和前置任务。条件满足的待办可以点 **领取**。
3. 在自己的任务里点 **更新进度**，修改状态和备注，或登记新增产物。遇到阻塞时设为 **受阻**，说明缺少的素材或决定。需要其他人复核时设为 **待复核**，写明要看的帧或时间。
4. 点任务卡上的 **生成交接**，预览台会带上共享目录和任务信息。有可用预览帧时还可附上截图。要转交未完成的任务，用 **移交** 记下接手说明并放回待领取。出片后可点 **登记版本**，填写共享目录内的预览文件路径。

### 用命令行操作

需要从 Agent 或脚本操作时，在预览台源码目录运行 `mv_review.py`。

#### 1. 建立共享工程文件

把 `$work` 改成已有的视频工程目录。首次运行 `init` 会在该目录创建 `mv_project.json`。已有进度文件时，用 `show` 读取并继续。用 `add` 登记任务。这里先登记字幕校对，再为总剪添加字幕依赖。

```powershell
$work = 'E:\output\我的视频工程'
python -B .\mv_review.py progress --workspace $work init --name '我的视频工程'
python -B .\mv_review.py progress --workspace $work add --id subtitles --title '校对字幕'
python -B .\mv_review.py progress --workspace $work add --id final-cut --title '合入字幕并导出' --depends-on subtitles
```

#### 2. 查看并领取任务

每个 Agent 使用自己稳定且不同的 `--agent` 名称。先用 `show` 看负责人、依赖和当前版本，领取成功后再开工。依赖项须达到 `done`，同一任务一次由一位 Agent 领取。

```powershell
python -B .\mv_review.py progress --workspace $work show
python -B .\mv_review.py progress --workspace $work claim --id subtitles --agent captions
```

#### 3. 更新进度

由任务负责人运行 `update`。尚在处理用 `doing`，受阻用 `blocked` 并写明缺件，有产物可复核用 `review`，达到交付要求后用 `done`。产物路径相对工程目录，`--output` 可重复填写。

```powershell
python -B .\mv_review.py progress --workspace $work update --id subtitles --agent captions --status review --output 'subtitles/zh.srt' --note '请复核 00:12–00:15 的断句'
```

#### 4. 交接给下一位 Agent

字幕复核完成后，负责人标记 `done`，总剪 Agent 就可以领取下游任务。需要把未完成的任务转给别人时，原负责人先用 `release` 退回待领状态，已登记的备注和产物会保留。接手者重新读取进度并用自己的名字领取。

```powershell
python -B .\mv_review.py progress --workspace $work update --id subtitles --agent captions --status done --note '已复核断句'
python -B .\mv_review.py progress --workspace $work claim --id final-cut --agent editor
```

总剪 Agent 导出并确认预览文件已存在后，用 `version` 登记供下一位 Agent 查看。

```powershell
python -B .\mv_review.py progress --workspace $work version --agent editor --label '预览 v3' --path 'renders/preview-v3.mp4' --note '已合入校对后的字幕'
```

把共享工程路径、任务 ID 和复核重点交给接手的 Agent。工程素材根目录已有 `mv_project.json` 时，点击预览台的 **交接给 Agent → 保存并复制交接**，复制的提示会同时包含审片状态和读取共享进度的命令。时间线与渲染仍由 `mv_preview_timeline.json` 描述，逐帧审片和已保存的编辑可用 `status` 查看。

多个 Agent 应指向同一份共享目录。释放任务、多机协作和版本发布的详细说明见 [多 Agent 视频协作](mv-preview-review/references/collaboration.md)。

## 在对话里接着做

已提交的编辑会写入本机工程记录。点 **交接给 Agent → 保存并复制交接**，把提示粘贴到下一轮 Agent 对话。提示带上当前工程的 skill 路径和读取参数，可附当前帧截图和本轮重点。Agent 可读取最新编辑状态，从当前画面接着审片或据此制作下一版。

Agent 用 `status` 读取状态，用 `watch` 等待编辑变化，用 `publish` 发布下一版时间线或视频片段。需要跨环境交接时，Agent 要能访问运行预览台的文件系统，或在它自己的环境中使用同一套可访问的数据和素材。

编辑历史按工程保存在 `data\review.sqlite3`。`data\assets` 保存选中的替换图片，`data\frames` 保存交接帧，`data\projects` 保存通用时间线。

### 让 Agent 自动发现 Skill

在仓库根目录运行安装器，将 Skill 注册到对应宿主。可以只选已经在用的宿主，也可以为所有支持的宿主一次安装。以下命令分别演示用户级安装和工作区安装。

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
2. **从 Agent 发起**。安装后在相应工作区开启对话，可以说“用 mv-preview-review 读取刚才的交接，检查字幕是否挡住人物”。要创建预览工程，可以说“用 mv-preview-review 把这批镜头、字幕和配乐整理成可直接导入的工程文件夹”。Claude Code 支持输入 `/mv-preview-review`，Codex 支持在提示中写 `$mv-preview-review`。在 Antigravity CLI 可以用 `/skills` 检查是否发现了 Skill。
3. **直接读取 skill**。也可以把 [SKILL.md](mv-preview-review/SKILL.md) 的本地路径交给 Agent，让它按文件里的流程读取工程状态。

### 支持的平台与验证

预览台已在 Windows 上用 Edge 验证。Claude Code、Codex 和 DeepSeek Harness（`dsh`）已验证能发现并加载 skill。Antigravity CLI（`agy`）和 Cursor 已校验安装路径与通用交接流程。其他能读取 `SKILL.md`、运行 Python 并访问素材目录的本地 Agent，可使用自定义安装路径。

安装包遵循 [Agent Skills 规范](https://agentskills.io/specification)。宿主的发现规则见 [Claude Code](https://code.claude.com/docs/en/skills#choose-where-skills-load)、[Antigravity CLI](https://antigravity.google/docs/customization-discovery?tab=cli#where-antigravity-looks)、[Cursor](https://cursor.com/docs/skills#skill-directories) 和 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/skill/skill-filesystem/README.md#roots-and-priority)。
