# TTS文本过滤插件 - 双语TTS扩展版

基于 [柯尔](https://github.com/Luna-channel) 的 [astrbot_plugin_tts_sanitizer](https://github.com/Luna-channel/astrbot_plugin_tts_sanitizer) 修改，新增双语TTS、语音Tool、MiniMax停顿标记等功能。

原插件通过透明包装 TTS Provider 过滤不适合语音朗读的内容（颜文字、特殊符号、网络用语等），不修改消息链，不产生额外消息。详细说明请参阅原项目。

## ✨ 功能一览

| 功能 | 说明 | 需要配置 |
|------|------|----------|
| 文字过滤 | 过滤颜文字、特殊符号、网络用语等 | 默认开启 |
| 双语TTS | 文字显示中文，语音朗读其他语言 | 翻译 Provider + `bilingual_tts` |
| 语音Tool | 模型主动判断何时发送语音 | `enable_speak_tool` |
| 语义停顿 | 小模型理解语义后填写 MiniMax 停顿位置和时长 | 小模型 Provider + `tts_pause_markers` |
| 朗读整理 | 小模型一次判断能不能念、整理台词、翻译、停顿、MiniMax 情绪 | 小模型 Provider + `voice_director` |

所有功能通过配置开关独立控制，关闭即恢复原版行为。

## 🆕 双语TTS

**核心效果**：文字显示中文，语音朗读其他语言（英语/日语/韩语等，可配置）。

### 工作原理

通过 AstrBot 中已配置的模型 Provider 实现；可单独选择一个便宜的小模型，不影响聊天模型：

```
主模型输出：今天心情很好呢~          ← 只输出中文，不需要额外指令
用户看到：  今天心情很好呢~          ← 纯中文文字
TTS调用时： 调翻译Provider → 英文   ← 仅在生成语音时才翻译
语音朗读：  I'm in a great mood~    ← 翻译后的语音
```

**优势**：
- 主模型不需要管翻译，不会出现标签暴露问题
- 翻译仅在TTS时触发，不浪费token
- 完美兼容AstrBot的分段发送功能（每段独立翻译）
- 可直接复用 AstrBot 已配置的模型，无需重复填写 API 地址和密钥
- 翻译可选便宜小模型，降低成本

### 配置

| 配置项 | 说明 | 默认值 |
|--------|------|--------|
| `bilingual_tts` | 双语TTS总开关 | `false` |
| `tts_language` | TTS朗读语言 | `English` |
| `translate_provider_id` | AstrBot 翻译模型 Provider | 空 |

`tts_language` 可以填任何语言名，例如：`English`、`Japanese`、`Korean`、`French`、`Spanish`、`German` 等。

`translate_provider_id` 会在面板中显示 AstrBot 自带的“选择提供商”控件。建议选择便宜、响应快的小模型。

## 🎤 语音Tool

让模型自己判断什么时候该发语音。用户说"说一句话"、"念给我听"、"用语音回答"等，模型会自动调用`speak`工具发送语音消息。

### 配置

在面板中开启 `enable_speak_tool` 即可。

语音Tool与普通语音、流式语音使用统一的文本处理流程。双语与 MiniMax 语义停顿同时开启时，一次小模型调用同时完成翻译和停顿；再做文字过滤、长度检查及停顿校验。

工具说明会引导主模型填写自然口语原文、保持角色语气，不自行翻译，不手写停顿标记、SSML 或动作说明。停顿交给独立小模型处理。

默认情况下，`speak` 工具只发送语音，不额外发送文字。用户明确需要文字或翻译对照时，模型可以通过 `caption` 参数附带一条可见翻译文本；`caption` 禁止填写原文。

## ⏸️ MiniMax语义停顿（v1.7.0）

移除旧版“逗号固定 1、句号固定 2”的规则。根据 [MiniMax 官方文档](https://platform.minimax.io/docs/api-reference/speech-t2a-http)，`<#x#>` 中的数字是**秒数**，不是拍数；合法范围为 0.01–99.99 秒，最多两位小数。

现在小模型先理解最终朗读文本的语义、情绪和节奏，再决定是否需要额外留白，并填写位置与时长：

- 普通短句、紧密短语、列举可完全不加标记，使用 TTS 自身的标点节奏。
- 需要安慰、犹豫、转折或强调时才添加停顿，不固定匹配标点、换行或字数。
- 提示模型日常对话通常只需约 0.1–0.6 秒，具体秒数由语义决定，这不是代码里的固定档位。
- 双语模式下，小模型在同一次请求中先理解并翻译，再为译文安排停顿，同时返回纯译文和带停顿译文；关闭双语也可单独使用。
- 严格校验模型只能插入合法标记，不能改写正文或标点；拒绝首尾停顿、连续停顿和不合法秒数。
- 联合输出中的停顿无效时保留纯译文；如果本地过滤改变了正文，也使用过滤后的纯译文，避免错位。整次请求失败、超时（15 秒）或没有有效译文时回退原文，不追加第二次模型请求。
- 仅规划停顿时，未选择模型、超时、空输出或校验失败均保留过滤后的原文及自然标点，不插入固定停顿。

### 配置

1. 在 `小模型 Provider（翻译 / 停顿 / 朗读整理）` 中选择一个模型（沿用 `translate_provider_id`）。
2. 开启 `tts_pause_markers`，TTS Provider 使用 AstrBot 的 MiniMax 适配器。
3. 重启插件或运行 `/tts_bi_reload`。

仅开启停顿时每段调用一次小模型；同时需要翻译和停顿时也只调用一次，不会在翻译后再发起停顿请求。流式语音逐片段处理，仍需等待该片段的小模型结果。

通过 Provider 类型或类名识别 MiniMax；其他引擎不调用停顿模型，也不接收插件生成的停顿标记。自定义适配器需在类型或类名中包含 `minimax`。旧版文本中的 `<#...#>` 标记在处理前移除，避免叠加。`max_length` 按不含停顿标记的文本计数。

`/tts_bi_test` 仅检查本地文字过滤，不调用小模型；实际语义停顿可开启 `debug_mode` 后生成语音查看日志。

## 🎙️ 朗读整理（v1.8.0）

参考柯尔的 [beta_tts](https://github.com/Luna-channel/astrbot_plugin_beta_tts)，把“小模型一次整理”的做法搬过来，但合成仍然走 AstrBot 原生 TTS：发不发语音、触发概率、分段回复、同时发文字都按 AstrBot 自己的设置。

开启 `voice_director` 后，每段要念的文字先交给小模型，一次调用完成：

- 判断这段适不适合念。不适合（整段代码、表格、长链接、报错等）就不合成，AstrBot 会照常发这段文字。判断标准可以在 `director_guidelines` 里改。
- 去掉动作描写、颜文字、Markdown 等念不出来的内容；之后仍会再过一遍本插件的文字过滤。
- 开了双语就顺便翻译；开了 `tts_pause_markers` 就顺便加停顿。
- MiniMax 上还可以：选这条语音的情绪（`director_emotion`）、把笑和叹气等动作换成 `(chuckle)`、`(sighs)` 语气词（`director_interjections`，仅 speech-2.8）、按用户要求调语速（`director_speed`）、加电话 / 回声等音效（`director_sound_effects`）。
- 会参考最近几轮对话（`director_context_count`），比如用户说过“小声点”“慢一点”。

情绪、语速等只改这一条语音的请求，不改服务商配置。双语时会把朗读语言一并告诉 MiniMax（`language_boost`），粤语可以填 `粤语`。

模型能用的情绪和语气词按 MiniMax 型号区分，`minimax_model_hint` 为 `auto` 时读取 TTS 服务商里的模型名。

小模型失败、超时或没给出台词时，按原来的翻译 / 停顿流程处理。超过 `max_length` 的文字不会调用小模型；字数按原文算，翻译后变长不影响。模型用 `speak` 主动发的语音不受这个字数限制。

### 配置

1. 选择 `小模型 Provider（翻译 / 停顿 / 朗读整理）`。
2. 开启 `voice_director`，按需开关情绪、语气词、语速、音效。
3. 在 AstrBot 里照常开启语音回复（`provider_tts_settings.enable`）和触发概率。

`speak` 语音 Tool 也走同一套整理。

## 🚀 安装

### 方法一：GitHub链接安装（推荐）

在AstrBot面板的插件管理中，使用仓库链接安装：

```
https://github.com/chenluQwQ/astrbot_plugin_tts_sanitizer_bilingual
```

安装后重启AstrBot。

### 方法二：ZIP上传安装

下载仓库ZIP，在AstrBot面板中上传安装，安装后重启AstrBot。

### 注意事项

- 如果已安装原版 `tts_sanitizer`，建议先卸载再安装本插件，避免TTS Provider被重复包装
- 首次安装后需要重启AstrBot
- 双语翻译需要 AstrBot `4.5.7` 或更高版本

## 🎮 命令

| 命令 | 说明 |
|------|------|
| `/tts_bi_test [文本]` | 测试文字过滤效果 |
| `/tts_bi_stats` | 查看插件状态和配置 |
| `/tts_bi_reload` | 重新加载配置 |

## 📝 快速上手

### 只用文字过滤（与原版功能一致）

安装即可，默认开启。

### 双语TTS

1. 开启 `bilingual_tts`
2. 设置 `tts_language`（如 `English`）
3. 在 `TTS翻译 Provider（小模型）` 中选择 AstrBot 已配置的模型
4. 重启AstrBot

### 语音Tool

1. 开启 `enable_speak_tool`
2. 重启AstrBot
3. 对bot说"说一句话"试试

## 原版功能

原版的所有功能均保留，包括：颜文字过滤、特殊符号清理、智能替换、重复字符压缩、超长文本保护、Live Mode 支持、干净卸载等。

详见原项目 [README](https://github.com/Luna-channel/astrbot_plugin_tts_sanitizer)。

## 致谢

感谢 [柯尔](https://github.com/Luna-channel) 开发的原版 TTS 文本过滤插件，本项目基于其 v1.0.1 版本修改。

## 📝 许可证

AGPL-3.0 License - 与原项目保持一致。
