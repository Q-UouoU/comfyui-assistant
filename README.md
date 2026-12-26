# ComfyUI 助手

> 本项目是个小工具，我不做运营维护。
> 全部代码、大部分系统提示词均由 AI 生成，我不太懂除 AI 绘图外的这些。
> 充值预算很紧，问题排查、BUG 修复、新功能开发全都随缘。

- 可以自由下载使用；
- Issue 我大概率不会回复，专业问题也听不懂；
- 提交 PR 我也基本不会处理；
- 如果你想要修复 BUG、增加功能，请直接 Fork 仓库自行修改分发。

---

把 ComfyUI 变成一个能对话的出图工作台。你用自然语言说想要什么，本地大模型理解意图，ComfyUI 执行渲染，图片直接回到聊天窗口。

全程本地运行，不联网、不调用云端 API、不产生费用。

![面板截图：左侧对话出图，右侧图库收图，LoRA 与底模在浮窗里点选](docs/panel-chat.png)

> 左侧说要求，右侧图库自动收图。浮窗里 LoRA 卡片的封面打了码——那些图是各 LoRA 作者的作品，本仓库不分发，你自己设。

---

## 它解决什么问题

ComfyUI 很强大，但要手动连节点、记参数、拼工作流。这个项目的目标是把这些收起：

- **说人话出图**：「画一个雨夜街头撑伞的女孩，电影感」→ 自动选模型、填参数、排队渲染
- **接着改**：「把背景改成白天」「换成短发」→ 在上一张图上做局部重绘，不是重新生成
- **自然语言调参**：「换成 30 步」「LoRA 权重降到 0.6」→ 映射到底层工作流
- **图库常驻**：出过的图在右侧栏随时翻、对比、复用
- **收藏与管理**：生成图连元数据一起留（提示词、seed、采样参数、模型与 LoRA），收藏夹可分组建收藏，之后按原参数复现或直接接着改

## 架构

四个本地服务，端口固定：

| 服务 | 端口 | 作用 |
|---|---|---|
| Open WebUI | 3000 | 聊天界面、会话存储、工具调用宿主 |
| 画廊 | 3030 | 历史图库、收藏夹、对比 |
| 文字模型 | 8080 | llama.cpp 跑的本地 LLM，理解你的话 |
| ComfyUI | 8188 | 真正画图 |

打开 3000 就够了，其余三个由它驱动。右侧图库通过前端注入嵌进主界面，不是 iframe。

```
你的话 → [3000 面板] → [8080 LLM 解析意图] → [tools/ 组装工作流] → [8188 ComfyUI 渲染]
                     ←────────────────── 图片 + 画廊 ←──────────────
```

## 目录结构

```
ComfyUI助手/
├── config/paths.json          ← 路径总闸，换机器只改这一个
├── tools/                     核心：工作流组装、路径解析、标签词典
│   ├── cmp_paths.py           路径解析与派生
│   ├── comfy_flow.py          工作流编排（最大的一块）
│   ├── tagdict.py             中文→英文标签翻译
│   ├── direct_upscale.py      直连放大执行器
│   ├── expression_detect.py   表情/情绪识别
│   └── nyalia_draw.py         轻量出图入口
├── functions/                 模型侧函数（上下文裁剪、强制出图）
├── skills/                    可被模型调用的技能定义
├── workflows/                 工作流模板（ComfyUI API 格式）
├── workflow_templates/        完整工作流 JSON
├── gallery/                   画廊服务
│   ├── server.py              3030 服务
│   ├── importer.py            图片入库、元数据提取
│   ├── assets/                前端（注入 3000 的 JS/CSS）
│   └── data/                  卡片与别名配置
├── tests/                     分层测试 L0–L4
├── *.ps1                      启动与运维脚本
└── 一键启动.bat               唯一入口
```

## 快速开始

### 前置

- Windows 10/11
- NVIDIA 显卡（24 GB 显存跑得动主流模型；更小的需要换量化版）
- Python 3.11（面板侧）/ 3.13（ComfyUI 侧）
- 已安装 ComfyUI、Open WebUI

### 步骤

```powershell
# 1. 把四个目录放在同一父目录下
#    <父目录>/{ComfyUI助手, openwebui, comfy, llm}

# 2. 改 config/paths.json
#    如果你的目录结构和上面一致，默认值就能用
#    不一致就改这一处，所有派生路径自动跟上

# 3. 自检
.\修复环境.ps1 -CheckOnly

# 4. 启动
.\一键启动.bat
```

首次启动要加载模型，1–3 分钟。之后打开 http://127.0.0.1:3000。

### 只跑测试

```powershell
.\run_all.ps1          # L0 语法 + L1 纯函数 + L2 契约 + L3 集成，约 5 秒
.\run_all.ps1 -Gpu     # 额外跑真机 E2E（要显卡 + 8188 在跑）
```

## 系统提示词

`prompts/` 下是四份 system prompt，对应四个模型身份（主助手 / Krea2 改图 / Anima 生图 / Krea2 生图）。

这是整套东西能"听懂人话"的关键：没有它，工具只能手动调用；有了它，用户说什么，模型知道该调哪个工具、传什么参数、什么时候不该动手。

详细说明见 [prompts/README.md](prompts/README.md)。
## LoRA 封面

**本仓库不含 LoRA 封面图**，这是有意的。

面板上的 LoRA 卡片封面，用的是各 LoRA 作者在 Civitai 上发布的展示图。那些图的版权归作者本人，本仓库没有权利随代码一起分发。所以 `gallery/assets/lora_covers/` 被 `.gitignore` 排除，仓库里是空的。

首次使用时，每个 LoRA 卡片会显示「**设置封面**」按钮：

1. 点按钮，选一张本地图片
2. 前端把图片读成 dataURL 传给 `/lora-cover` 接口
3. 服务端压缩后存进 `gallery/assets/lora_covers/`

之后这个封面就存在你自己的机器上，不会上传到任何地方。

如果你从原项目迁移过来，想沿用原有封面，把图片放进 `gallery/assets/lora_covers/`，再在 `gallery/data/lora_cards.json` 里把每项的 `cover` 指到对应文件名即可。那个 JSON 也在 `.gitignore` 里，属于本地配置。

不设封面也能正常使用，只是卡片显示「无封面」占位。

## 配置

`config/paths.json` 是唯一的路径来源。原则：

- **可以写相对路径**，相对项目根（`..\comfy\ComfyUI` 这种）
- **派生路径不写**：给了 `comfyui_root`，`comfyui_output` / `comfyui_input` 自动推
- **环境变量可临时覆盖**：`CMP_COMFYUI_ROOT`、`CMP_OWUI_ROOT`、`CMP_LLAMA_EXE`、`CMP_LLM_MODEL`

代码里不要写死路径，一律走 `cmp_paths.path("key")`。

## 测试分层

| 层 | 内容 | 需要什么 |
|---|---|---|
| L0 | 语法、关键文件哈希基线 | 无 |
| L1 | 纯函数（路径解析、标签翻译） | 无 |
| L2 | 契约（工作流结构、接口字段） | 无 |
| L3 | 集成（画廊 HTTP、覆盖字段） | 3030 在跑 |
| L4 | 真机 E2E（真出图、像素级断言） | GPU + 8188 |

L4 默认不跑，只在发版前手动执行。

## 与上游的关系

本项目是**编排层**，不是模型也不是推理引擎。它站在这些项目之上：

- [ComfyUI](https://github.com/comfyanonymous/ComfyUI) — 渲染引擎，GPL-3.0
- [Open WebUI](https://github.com/open-webui/open-webui) — 聊天界面与工具调用宿主，有独立许可
- [llama.cpp](https://github.com/ggerganov/llama.cpp) — 本地推理，MIT
- 各模型权重 — 各自许可不同，**不在本仓库内**

本仓库只包含编排代码与前端资源。用它之前请确认你手上的模型许可允许你的使用方式。

## 许可

本仓库代码采用 MIT 许可，见 [LICENSE](LICENSE)。

上游组件、模型权重、字体与其他第三方资源遵循各自许可，不受本许可影响。