# LiveTrans SimulCore Colab 训练与导出指南

本目录提供两个可直接上传至 [Google Colab](https://colab.research.google.com/) 一键运行的 Jupyter Notebook，用于零本地显卡成本定制 LiveTrans 的**极速本地同传翻译模型**与**抗 BGM 领域语音识别模型**。

## 1. 该运行哪一个 Notebook？

| Notebook | 目标场景 | 输出产物 | 适配 LiveTrans 模式 |
|---|---|---|---|
| `livetrans_distill_spoken_mt_colab.ipynb` | 口语同传翻译加速、自定义术语表、Wait-k 流式草稿零跳字 | CTranslate2 `int8` 模型包（含 `model.bin` + `tokenizer.json` + `livetrans-translate-model.json`） | `内置本地极速 (local)` / `双层推测 (hybrid)` |
| `livetrans_finetune_stt_colab.ipynb` | 强 BGM 直播降幻觉、中/英/日混说、游戏/技术专有名词识别 | SenseVoice `model.int8.onnx` + `tokens.txt` **或** Whisper-Turbo CTranslate2 模型包（含 `livetrans-model.json`） | 本地语音识别 (`sensevoice-small` / `whisper`) |

## 2. 推荐 GPU 规格与预计耗时

在 Colab 菜单选择 **代码执行程序 → 更改运行时类型 → 硬件加速器 GPU** 后，点击「全部运行」即可（默认参数已针对 16GB T4 做好 4-bit QLoRA 与梯度检查点保护）：

| Notebook / 路线 | 数据规模示例 | T4 (16GB, 免费版) | L4 (24GB, Pro) | A100 (40GB, Pro) |
|---|---|---:|---:|---:|
| Spoken MT v2 (`tencent/Hy-MT3-1.8B` + `Hy-MT3-7B` 蒸馏) | 1,200 句多源语料（含 Wait-k 约 2,200 条） | ~20–25 min（~6 GB VRAM） | ~8–12 min（~7 GB VRAM） | ~4–6 min（~8 GB VRAM） |
| Spoken MT v2 超轻版 (`Qwen/Qwen3.5-0.8B` + `Hy-MT3-7B` 蒸馏) | 1,200 句多源语料 | ~12–16 min（~5 GB VRAM） | ~5–8 min（~6 GB VRAM） | ~3–5 min（~7 GB VRAM） |
| STT Track A (`SenseVoice-Small` CTC/LoRA) | 400–2,000 条语音 + BGM 增强 | ~8–20 min（~5 GB VRAM） | ~4–10 min（~6 GB VRAM） | ~2–5 min（~7 GB VRAM） |
| STT Track B (`Whisper-Large-v3-Turbo` LoRA) | 400–2,000 条语音 + BGM 增强 | ~18–35 min（~12 GB VRAM） | ~8–15 min（~13 GB VRAM） | ~4–8 min（~14 GB VRAM） |

## 3. 使用自有数据与强教师蒸馏

- **高质量公开多源语料（默认自动加载）**：`neulab/ted_multi`（英/日/韩 → 简体中文真实 TED 演讲连续上下文）、`yipyany/ted-translation-decisions-en-zh`（真实专业术语决策）、`wmt/wmt19` / `news_commentary` 与 `Amani27/massive_translation_dataset` 短口语指令，并经过 OpenCC `t2s` 简繁归一化。
- **导入自有 LiveTrans 录制数据**：在配置单元格将 `UPLOAD_OWN_DATA = True`，运行数据准备单元格即可弹出 Colab 上传框，直接选择 LiveTrans `records/*.jsonl` 录制文件（或平行 TSV / 16kHz WAV + manifest）。
- **强教师模型蒸馏（Spoken MT）**：
  - **本地 7B 教师（默认，免 API Key）**：`TEACHER_MODE = "local"` 直接在 Colab GPU 加载 4-bit `tencent/Hy-MT3-7B`，自动为 Wait-k 流式前缀与口语整句生成高质量简体中文蒸馏标签。
  - **外部 API 教师（可选）**：在 Colab 左侧边栏点击钥匙图标（**Secrets**），新增 `TEACHER_API_KEY` 并开启笔记本访问权限，将 `TEACHER_MODE = "api"` 并填写 `TEACHER_BASE_URL` 与 `TEACHER_MODEL`（切勿明文写入密钥）。

## 4. 在 LiveTrans 中加载导出的 `.zip`

两个 Notebook 最后一个单元格会自动打包并触发浏览器下载 `<model-name>.zip`。

### 加载本地同传翻译模型包（`livetrans_distill_spoken_mt_colab.ipynb`）

1. 解压 `.zip`，确认目录内包含 `model.bin`、`config.json`、`tokenizer.json` 与 `livetrans-translate-model.json`。
2. 放置到 LiveTrans 本地翻译模型目录，或直接记下解压路径：
   - 源码 / 虚拟环境运行：`<venv>/livetrans-models/translate/<模型目录>`
   - Windows 打包版桌面应用：程序所在目录下的 `models/translate/<模型目录>`
   - macOS 打包版桌面应用：`~/Library/Application Support/livetrans/models/translate/<模型目录>`
3. 打开 LiveTrans **翻译设置**：
   - 将翻译后端切换为 **内置本地极速 (`local`)** 或 **双层推测 (`hybrid`)**。
   - 在本地翻译模型项选择该模型（或直接填入解压后的目录路径）。

### 加载领域语音识别模型包（`livetrans_finetune_stt_colab.ipynb`）

1. 解压 `.zip`，确认目录内包含 `livetrans-model.json` 以及：
   - SenseVoice 路线：`model.int8.onnx`、`tokens.txt`
   - Whisper-Turbo 路线：`model.bin`、`config.json`、`tokenizer.json`
2. 放置到 LiveTrans 语音识别模型目录：
   - 源码 / 虚拟环境运行：`<venv>/livetrans-models/<模型目录>`
   - Windows 打包版桌面应用：程序所在目录下的 `models/<模型目录>`
   - macOS 打包版桌面应用：`~/Library/Application Support/livetrans/models/<模型目录>`
3. 在 LiveTrans **语音识别设置**中选中该模型或填入其绝对目录路径。
   常规中英混说或欧洲语场景可直接下载内置的 2026 纯 ONNX 模型：`x-asr-zh-en`（168 MB，极速中英+标点）、`x-asr-zh-en-streaming`（480ms 缓存流式）与 `parakeet-tdt-0.6b-v3`（英语及 24 门欧洲语）。

## 5. 本地复现与回归验收命令

下载模型后，可在仓库根目录用配套脚本做离线端到端基准与质量回归验证：

```bash
# 1. 从本地 LiveTrans records/ 离线构造 Wait-k ChatML 训练集
python scripts/train/prepare_spoken_mt_data.py --input records/ --output train_spoken_mt.jsonl

# 2. 评测同传翻译质量（chrF / 术语命中率 / 前缀稳定性 / p50 & p95 延迟）
python scripts/train/eval_simul.py --dataset val.jsonl --backend local-ct2 --local-mt-model <模型目录>

# 3. 端到端同传延迟与草稿跳字率基准（对照 v0.3 Ollama 650ms TTFT 基线）
python scripts/bench_pipeline.py --wav sample_16k.wav --model sensevoice-small --simul --translate-backend local-ct2 --local-mt-model <模型目录>

# 4. 30 秒纯 BGM 非人声幻觉拦截验收
python scripts/bench_pipeline.py --synthetic-nonspeech --model <STT模型目录>
```
