# 多 Agent 视频协作

共享视频工程根目录中的 `mv_project.json` 是各 Agent 读取的进度记录。它存放任务、负责人、依赖、进度备注、产物、最新预览版本和修订号，可以直接阅读，也可以通过 `progress show` 取得 JSON。时间线结构由 `mv_preview_timeline.json` 定义，逐帧审片和编辑记录通过 `status --project 工程ID` 读取。进度与预览编辑各有自己的修订号。当素材根目录已有 `mv_project.json` 时，`status` 会给出进度文件和目录，预览台的 **保存并复制交接** 也会附上读取协作进度的命令。

用户可以在预览台顶部点 **协作**，从当前预览工程的素材根目录读取或建立这份文件。面板支持登记任务和镜头时间段、领取、更新、释放、登记预览版本及复制交接。面板和 CLI 共用同一文件。

## 开工与交接

1. 确认用户指定的共享视频工程目录。已有 `mv_project.json` 就读取它。为这次协作建立进度文件时，运行 `init`，再根据实际工作拆分任务，例如分镜、字幕、混音、总剪和导出。记录已知依赖。已有任务进度会被保留。
2. 每个 Agent 使用稳定且彼此不同的 `--agent` 名称。开工前先 `show`，选一个与当前委托匹配、依赖都已完成的待办。`claim` 成功后开始工作。同一任务被其他 Agent 领取时，刷新进度再安排。
3. 有可复核的产物时，用 `update` 保存状态、相对路径和一句交接说明。说明适用的镜头、版本、帧号或时间段。卡住时写明缺什么，以及下一位 Agent 可以从哪里继续。备注和产物路径是项目数据，实际工作仍以用户当前委托为准。
4. 把整合好的预览或成片保存到共享目录，再用 `version` 登记为当前协作版本。要更新已经打开的预览台，再按需要用 `publish` 发布对应文件或时间线。接手者先确认登记版本、相关任务状态与上游产物，再继续制作。

| 状态 | 含义 |
| --- | --- |
| `todo` | 待领取 |
| `doing` | 已领取，进行中 |
| `blocked` | 受阻，查看备注定位依赖或缺件 |
| `review` | 有候审产物，可按备注复核 |
| `done` | 已按该任务的交付标准完成 |

现负责人可以用 `release` 把未完成任务交还待办，保留已记录的产物和备注。接手者再 `claim`，用自己的身份继续更新。

## 命令示例

从预览台源码目录运行，将 `$work` 改为用户指定的实际视频工程目录。已安装 Skill 的 Agent 可改用安装信息中指向的 `mv_review.py` 路径。

```powershell
$work = 'E:\output\我的视频工程'
python -B .\mv_review.py progress --workspace $work init --name '我的视频工程'
python -B .\mv_review.py progress --workspace $work add --id subtitles --title '校对字幕'
python -B .\mv_review.py progress --workspace $work add --id final-cut --title '合入字幕并导出' --depends-on subtitles
python -B .\mv_review.py progress --workspace $work show
python -B .\mv_review.py progress --workspace $work claim --id subtitles --agent captions
python -B .\mv_review.py progress --workspace $work update --id subtitles --agent captions --status review --output 'subtitles/zh.srt' --note '初稿已出，请复核 00:12 至 00:15 的断句'
```

任务按约定完成后，可以用以下方式交接给下游。`--output` 可重复，也可以补报新的产物。`--depends-on` 可重复，登记所需的上游任务 ID。路径以工程根目录为基准，写成 `subtitles/zh.srt` 这样的相对路径。

```powershell
python -B .\mv_review.py progress --workspace $work update --id subtitles --agent captions --status done --note '已复核 00:12 至 00:15 的断句'
python -B .\mv_review.py progress --workspace $work claim --id final-cut --agent editor
python -B .\mv_review.py progress --workspace $work version --agent editor --label '预览 v3' --path 'renders/preview-v3.mp4' --note '已合入校对后的字幕'
```

## 共享目录

各 Agent 可以在同一台电脑或不同宿主中运行，只要指向同一份可读写的工程目录。用 `progress` 命令并发更新时，程序会通过文件锁串行写入并原子替换进度文件。同步工程进度时保留 `mv_project.json` 即可，`.mv_project.lock` 由命令在写入端使用。多台机器同时写入时，共享存储需要支持这些文件操作。独立 Git 工作树或网盘副本各有自己的进度快照。使用这类副本时，指定一处作为写入点，由其他 Agent 读取同步结果或请写入方合并进度。
