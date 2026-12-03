# 素材时间线

推荐在 AI 生成的**工程文件夹**根目录写出 **`mv_preview_timeline.json`**。用户在 MV 预览台「新建工程」中选中该工程文件夹时，会按 `mv_preview_timeline.json` → `timeline.json` → `.mv-preview/timeline.json` 的优先级自动校验并导入完整时间线；所有图层的相对 `src` 路径均以该工程文件夹根目录为基准解析。

以下示例把视频作为底层，把图片和字幕叠在其上，并在第 0 秒开始放配乐。把示例路径换成工程目录下实际存在的文件。

```json
{
  "schema": 1,
  "width": 1920,
  "height": 1080,
  "fps": 30,
  "layers": [
    {"id": "shot-01", "kind": "video", "src": "镜头/街景.mp4", "start": 0, "end": 8, "in": 1.5, "volume": 0},
    {"id": "music", "kind": "audio", "src": "音轨/配乐.wav", "start": 0, "end": 8, "volume": 0.8},
    {"id": "logo", "kind": "image", "src": "图片/片名.png", "start": 1, "end": 5, "x": 960, "y": 280, "width": 820, "height": 270},
    {"id": "sub-01", "kind": "text", "text": "转过这条街", "start": 2, "end": 4.5, "x": 960, "y": 915, "size": 62, "color": "#ffffff"}
  ]
}
```

- 时间以秒计，区间包含 `start`，到 `end` 结束。可用 `duration` 延长时间线至最后一层以后。帧率范围是 1 至 120，画布每边范围是 160 至 4096 像素。
- `layers` 从底到顶绘制。`x`、`y` 是中心点，以画布左上角为原点，向右和向下为正。图片与视频默认在全画幅内等比缩放。也可以指定 `width`、`height`、`opacity` 和 `fit`，其中 `fit` 可填 `contain` 或 `cover`。
- 音视频可用 `in`、`rate`、`volume` 控制素材入点、播放速度和音量。预览读取所选目录中的资产。播放能力取决于浏览器能否解码相应格式。
- `id` 用小写字母、数字、连字符或下划线，并以字母或数字开头。发布新版时为同一语义图层保留 `id`，给不同内容的图层分配新 `id`，避免把旧修订套给无关内容。想保留不同版本的资产时，给新素材使用独立文件名。
- 通用时间线的逐帧按这里的 `fps` 采样时间线。版本区打开独立视频时，预览台使用 FFmpeg 读取视频时间戳并按显示顺序定位媒体帧，包括可变帧率视频。
## 剪辑命令

先用 `timeline --project 工程ID` 取 `revision` 和片段 ID。用 `timeline --project 工程ID --edit-json 操作文件.json` 提交一项操作。操作文件可包含 `revision`，防止覆盖刚发生的时间线修改。

| `op` | 操作字段 |
| --- | --- |
| `add` | `kind` 为 `audio`、`video` 或 `image`，`path` 为本地素材路径，`at` 为时间线秒数。视频可将 `mode` 设为 `insert` 以顺延，或设为 `overlay` 以叠加。图片可用 `length` 指定秒数（默认 3）。 |
| `update` | `id` 和 `fields`。音视频可更改 `start`、`end`、`in`、`volume`、`rate`、`fadeIn`、`fadeOut`；音频还支持 `loops`（播放次数）和 `loopLength`（单次时长，单位为时间线秒）。文字和图片只能改 `start`、`end`。 |
| `trim` | `id`、`edge`（`start` 或 `end`）和 `at`：把片段的开头或结尾移到 `at`。 |
| `split` | `id` 和片段内部的 `at`。新旧片段会保留切分前的音频播放相位。 |
| `remove` | `id`。 |
| `subtitles` | 导入歌词或字幕：`path`（本地 SRT / LRC）或 `content`（文件文字，配合 `name` 判断格式）；`mode` 为 `replace`（替换之前导入的字幕，默认）、`append` 或 `clear`；可选 `offset`（整体偏移秒数）和 `skipNotes`（默认跳过只有方括号的标注行）。每句成为 `id` 以 `sub-` 开头的文字图层。 |
| `beats` | `bpm`（数字或 `null`）、`offset`（首拍秒数）、`markers`（时间线秒数列表）。 |

导出可用 `export --project 工程ID --format webm --bitrate 8000`。在播放范围内导出时同时提供 `--start` 和 `--end`。`--resolution` 指定短边像素（`720`、`1080`、`1440`、`2160`），`--fps` 指定输出帧率，例如 4K 24fps 成片用 `--resolution 2160 --fps 24 --bitrate 60000`。需要让预览台跟进时，再使用 `publish`。

时间线上的全部文字图层（含预览台里改过的字）可在预览台导出为 SRT，也可直接读取 `http://127.0.0.1:端口/api/工程ID/subtitles.srt`。
