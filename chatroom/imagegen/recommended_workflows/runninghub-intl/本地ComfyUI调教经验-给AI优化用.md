# 本地 ComfyUI 调教经验（环境与工作流基线）

这份文档是给新人用户留的本地 ComfyUI 实战记录，也是可以直接整份贴给 AI 的「现状说明书」。

白话说用途：前阵子我在本机跑 Z-Image 的出图工作流，一开始皮肤又蜡又油、AI 味很重，改完提示词和 LoRA 之后又变成一张要三分钟。后来查明三分钟根本不是提示词或步数的锅，而是显卡驱动和 PyTorch 版本没对齐。这份文档把「当时怎么改的、哪些参数定下来了、环境到底卡在哪一层、怎么验证和回滚」全记下来。以后不管是新人照着装，还是把这份文档丢给 AI 让它继续帮你调工作流、查变慢、改画质，AI 都能直接拿到准确现状，不用再一遍遍猜、也不用你手打一堆路径和参数。

---

> **以下为对 AI 友好型表述。所有字段为已核验事实，单位、路径、版本号、参数值均按实测记录，不含推测性表述。推断与建议单独标注。**

# Local ComfyUI Optimization Baseline (Machine-Readable Context)

## 0. Instruction for AI Agents

**Document role**: Ground-truth state snapshot of a local ComfyUI installation, intended as context for subsequent workflow / performance optimization requests.

**Mandatory evaluation order** (do not skip layers):

1. Environment / driver / compute backend layer
2. Model & LoRA loading layer
3. Sampler parameters (`steps`, `cfg`, `sampler`, `scheduler`)
4. Prompt text layer

**Evidence policy**: Diagnose from `comfyui.log` and actual tensor metadata before modifying JSON parameters. Do not attribute slow inference to prompt length or CLIP size without timing evidence.

**Change policy**: Modify the minimum number of fields required. Preserve node topology and link IDs unless explicitly requested. Report changed fields, verification method, and rollback procedure after every edit.

**Verification policy**: `node --check` / JSON parse / HTTP 200 do not constitute acceptance. Acceptance requires: (a) real image generation in ComfyUI, (b) zero relevant warnings in `comfyui.log`, (c) visual confirmation by the user.

---

## 1. Hardware & Software Baseline (Verified)

| Item | Verified Value | Verification Source |
|---|---|---|
| GPU | NVIDIA GeForce RTX 3070 Laptop GPU, 8192 MiB (Ampere, SM86) | `nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader` |
| NVIDIA driver | **580.88** (upgraded from 566.14) | same |
| ComfyUI version | **0.47.5** (Comfy Desktop managed) | `comfyui_version.py` |
| PyTorch | **2.12.1+cu130** (upgraded from 2.12.1+cu126) | `comfyui.log` line 63: `[INFO] pytorch version: 2.12.1+cu130` |
| torchvision / torchaudio | `0.27.1+cu130` / `2.11.0+cu130` | `.venv/Lib/site-packages` dist-info |
| Python runtime | Comfy Desktop standalone `.venv` (Python 3.13) | `.venv/Scripts/python.exe` |
| `comfy_kitchen` cuda backend | `available: True, disabled: False` | `comfyui.log` line 57 |
| `comfy_kitchen` triton backend | `available: False, disabled: True` (`No module named 'triton'`) | `comfyui.log` line 58 |
| CUDA 13 minimum driver | >= 580 (NVIDIA CUDA 13.0 Release Notes, Table 2) | Official release notes |

**Key paths**:

```
ComfyUI root      : %LOCALAPPDATA%\Comfy-Desktop\ComfyUI-Installs\helowode\ComfyUI
Python runtime    : <ComfyUI root>\.venv\Scripts\python.exe
Log file          : %LOCALAPPDATA%\Comfy-Desktop\ComfyUI-Installs\helowode\logs\comfyui.log
Shared models     : %LOCALAPPDATA%\Comfy-Desktop\ComfyUI-Shared\models
Workflow JSON     : <ComfyUI root>\user\default\workflows\Z-Image AsianUtopian 本地生图.json
Official env pkg  : %LOCALAPPDATA%\Comfy-Desktop\ComfyUI-Cache\download-cache\v0.42.1-env1_win-nvidia\comfyui-standalone-win-nvidia-v0.42.1-env1.7z
```

---

## 2. Model Inventory (Files Actually Referenced)

| Role | File | Size | Notes |
|---|---|---|---|
| UNET (base) | `2127_hina_zImageTurbo_AsianUtopian_v4.6_int8-convrot.safetensors` | 5.8 GB | INT8 ConvRot, groupsize=256, 202 quantized layers; Z-Image Turbo architecture |
| Text encoder | `qwen_3_4b_fp8_mixed.safetensors` | 5.63 GB (5.3 GiB) | `type: qwen_image`; mixed precision, **not full FP8** |
| VAE | `ae.safetensors` | 320 MB | Standard Flux AE; not a source of waxy skin |
| LoRA #1 | `NSFW_master_ZIT_000017532.safetensors` | 593 MB | `dim=128`; thematic / NSFW style |
| LoRA #2 | `Z-siwas_lora_v1.safetensors` | 325 MB | ai-toolkit, 3000 steps; realism / gloss bias |
| Not loaded | `pantyhose_fix_v2.safetensors` | 163 MB | Present in `models/loras`, **NOT referenced by any node**; zero runtime cost |

**Text encoder actual tensor composition** (measured from `data_offsets` in safetensors header):

| Dtype | Bytes | Share |
|---|---|---|
| BF16 | 3.27 GB | 58.1% |
| F8_E4M3FN | 2.33 GB | 41.3% |
| U8 / F32 | ~0.03 GB | 0.6% |

**Base model provenance** (from safetensors `__metadata__`): merged checkpoint `0.6 * model_merged + 0.4 * v4.0`; `model_merged` itself bakes in `AsianMix v5.0` (0.6) and `TQD` style LoRA (0.3). INT8 ConvRot quantization reported mean relative error 0.87%, cosine similarity > 0.9999. Therefore the base model already carries multiple stacked "creamy skin / glossy finish" aesthetic biases before any runtime LoRA.

---

## 3. Root Cause of the 3-Minute Generation: Three-Layer Dependency Lock

**Symptom (before fix)**: 16 steps took ~170-200 s (`11-12 s/it`); 10 steps took ~50-65 s (`5-6 s/it`).

**Root cause**: RTX 3070 Laptop (Ampere) has INT8 Tensor Cores but **no native FP8 Tensor Cores**. ComfyUI 0.47.5's `comfy/quant_ops.py` enforces:

```python
cuda_version = tuple(map(int, str(torch.version.cuda).split('.')))
if cuda_version < (13,):
    ck.registry.disable("cuda")
    logging.warning("WARNING: You need pytorch with cu130 or higher to use optimized CUDA operations.")
```

With `torch 2.12.1+cu126`, all `comfy_kitchen` CUDA kernels were disabled; logs showed `WARNING: PYTORCH CUDA VERSION BELOW 13.0` and `Found comfy_kitchen backend cuda: ... 'disabled': True`. Every INT8 ConvRot layer had to be dequantized to BF16 with grouped Hadamard rotation before matrix multiplication, paying a dequantization tax on each step.

**Dependency chain (all three links required)**:

```
NVIDIA driver >= 580  ->  CUDA 13 runtime available
        |
PyTorch build == cu130 ->  comfy_kitchen cuda backend enabled (disabled: False)
        |
INT8 ConvRot native kernels (int8_linear, dequantize_int8_convrot_weight, ...)
```

**Verified timing after fix** (same workflow, same 832x1216 canvas, same base model):

| Steps | Sampler time | `s/it` | `Prompt executed` |
|---|---|---|---|
| 10 | 8 s | ~1.15-2.14 | 15.97 s |
| 12 | 32 s | 2.47 | 51.06 s (incl. first model init) |
| 14 | 38 s | 2.72 | 43.10 s |
| 16 | 37 s | **2.34** | **42.62 s** |

Baseline 16-step duration dropped from ~170-200 s to 42.62 s (~76-79% reduction) with **zero quality loss**. Step count affects sampling time linearly; environment fix changed per-step cost by ~4-5x.

---

## 4. Environment Change Log & Rollback

### 4.1 Driver

- From `566.14` to `580.88` (NVIDIA GeForce Game Ready WHQL, notebook package, `580.88-notebook-win10-win11-64bit-international-dch-whql.exe`, 890.81 MB).
- Official page: `https://www.nvidia.cn/geforce/drivers/details/251291`
- Installation option: custom install + clean install; reboot required.
- Verified by `nvidia-smi` after reboot.

### 4.2 PyTorch Suite

Comfy Desktop's official environment archive (`v0.42.1-env1_win-nvidia/...7z`) already ships **cu130**. The installed `.venv` had been downgraded to cu126 three minutes after environment creation (to accommodate driver 566.14). Restoring cu130 is therefore returning to the official default, not patching the desktop app.

Files replaced in `<ComfyUI root>\.venv\Lib\site-packages`:

```
torch, torch-2.12.1+cu130.dist-info
torchvision, torchvision-0.27.1+cu130.dist-info
torchaudio, torchaudio-2.11.0+cu130.dist-info
torchgen
```

Extraction source inside 7z: `standalone-env/Lib/site-packages/<item>`.

**Backup convention**: all previous cu126 entries were renamed in place to `<name>.bak_cu126` in the same `site-packages` directory. No files were deleted.

**Rollback**: stop ComfyUI, remove or rename the cu130 entries, strip the `.bak_cu126` suffix from all backup entries. Driver 580.88 is backward compatible with CUDA 12 and does not need rollback.

**Verification commands**:

```bash
nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader
<ComfyUI root>\.venv\Scripts\python.exe -c "import torch; print(torch.__version__, torch.version.cuda, torch.cuda.is_available())"
# Expected: 2.12.1+cu130 13.0 True
```

Log acceptance criteria:

```
[INFO] pytorch version: 2.12.1+cu130
[INFO] Found comfy_kitchen backend cuda: {'available': True, 'disabled': False, ...}
# Absent: PYTORCH CUDA VERSION BELOW 13.0
```

---

## 5. Workflow State: `Z-Image AsianUtopian 本地生图.json`

Topology: **13 nodes / 14 links**. Node IDs and link IDs unchanged from original.

### 5.1 Node Parameter Table

| Node ID | Type | Title | Parameters (current) |
|---|---|---|---|
| 1 | `UNETLoader` | 底模 UNET | `unet_name=2127_hina_zImageTurbo_AsianUtopian_v4.6_int8-convrot.safetensors`, `weight_dtype=default` |
| 2 | `CLIPLoader` | 文本编码器 CLIP | `clip_name=qwen_3_4b_fp8_mixed.safetensors`, `type=qwen_image`, `device=default` |
| 3 | `VAELoader` | VAE | `vae_name=ae.safetensors` |
| 4 | `KSampler` | 出图引擎 | `steps=16`, `cfg=1.1`, `sampler_name=euler`, `scheduler=simple`, `denoise=1`, `control_after_generate=randomize`, `seed=936996309743986` |
| 5 | `CLIPTextEncode` | 正面词 ① · 主体描述 | see 5.2 |
| 6 | `CLIPTextEncode` | 负面词 · 不想要的内容 | see 5.2 |
| 7 | `EmptyLatentImage` | 画布尺寸 | `width=832`, `height=1216`, `batch_size=1` |
| 8 | `VAEDecode` | VAE 解码 | — |
| 10 | `SaveImage` | 保存图片 | `filename_prefix=local_test` |
| 11 | `CLIPTextEncode` | 正面词 ② · 共用约定（画风/环境） | see 5.2 |
| 12 | `ConditioningConcat` | 合并两段正面词 | — |
| 13 | `LoraLoaderModelOnly` | LoRA 一号 | `lora_name=NSFW_master_ZIT_000017532.safetensors`, `strength_model=0.10` |
| 18 | `LoraLoaderModelOnly` | LoRA 二号 | `lora_name=Z-siwas_lora_v1.safetensors`, `strength_model=0.20` |

Load order: `UNET(1) -> LoRA(13, 0.10) -> LoRA(18, 0.20) -> KSampler(4)`. CLIP path: `CLIP(2) -> Positive(5) + Negative(6)`; `CLIP(3) -> Positive(11)`; `ConditioningConcat(12)` merges `11` and `5` into `KSampler.positive`.

### 5.2 Prompt Text (Exact Current Values)

**Node 5 — Positive ① (subject)**:

```
18岁女孩，浅金半编发长波浪，珍珠流苏发饰，精致公主打扮，华丽公主头饰，珍珠细发箍，蓬蓬公主长裙，白色大腿袜，白色玛丽珍皮鞋，跪坐在柔软床品上，含蓄自然表情，淡妆，肤色自然不泛红，腰肢纤细，胸部暴露，臀部圆润，裙摆铺展，大腿袜贴合腿部，浅米色卧室背景，柔和窗边侧光，写实人像摄影，自然皮肤质感，可见细微毛孔与汗毛，柔和漫反射，浅景深，细腻面料纹理，优雅端庄氛围，自然色调，画面细节丰富，高分辨率，
```

**Node 6 — Negative**:

```
最差画质，低画质，普通画质，模糊，低分辨率，畸形，肢体错误，多余肢体，多手指，缺手指，手部崩坏，塑料皮肤，蜡像皮肤，油光，皮肤发亮，高光过强，反光，湿润感，汗湿，过度磨皮，涂抹感，磨皮感，皮肤过于光滑，腮红过重，红脸颊，卡通，动漫，插画，手绘，3D渲染，CG，HDR，锐化过度，色彩过饱和，重滤镜，液化变形，五官扭曲，水印，文字，logo，oily skin, glossy skin, waxy skin, airbrushed, plastic, specular highlight, CGI
```

**Node 11 — Positive ② (shared lighting / style convention)**:

```
自然光人像摄影，左侧柔和窗光为主光源，低对比柔光，暖米色低饱和色调，高光柔和滚降，轻微胶片颗粒，浅景深背景虚化，皮肤保留真实微纹理与细微毛孔，无油光无强反光，未修图原片直出，50mm定焦镜头
```

**Prompt design rationale**: Node 5 carries subject identity and is user-editable; Node 11 carries invariant photographic conventions and should be preserved across subject changes. Node 6 targets physical skin-material defects (`waxy`, `glossy`, `specular`) in both Chinese and English because Qwen3-4B responds more consistently to concrete material terms.

---

## 6. Quality Tuning Record: Eliminating "Waxy / AI" Skin

### 6.1 Original Symptoms

- Waxy / plastic skin with strong specular highlights on abdomen and chest.
- Over-saturated blush on cheeks.
- Flat, smoothed-out skin texture lacking pores and fine hair.

### 6.2 Four Identified Causes

1. Base model already bakes multiple Asian-aesthetic LoRAs (`AsianMix v5.0` 0.6 + `TQD` 0.3), biasing toward creamy, uniformly lit skin.
2. Two runtime LoRAs stacked on top (`NSFW_master_ZIT` 0.3 + `Z-siwas_lora_v1` 0.4); both push gloss / sharpness, overshooting on an already seasoned base.
3. `steps=10`, `cfg=1.0` (euler/simple) is the fastest Turbo setting: low-frequency structure resolves, high-frequency skin micro-detail does not.
4. Original Node 11 requested "手机随手拍、明暗对比明显、室内灯光昏黄混合", directly conflicting with the target reference (single soft window light, low contrast, warm beige desaturated palette, soft highlight roll-off). Original Node 5 also requested "害羞脸红表情", amplifying blush.

### 6.3 Parameter Delta (Before -> After)

| Node | Field | Before | After | Purpose |
|---|---|---|---|---|
| 4 KSampler | `steps` | 10 | **16** | Allow high-frequency skin micro-texture to resolve |
| 4 KSampler | `cfg` | 1.0 | **1.1** | Keep <= 1.5 for distilled Turbo model; higher CFG causes plasticization |
| 13 LoRA #1 | `strength_model` | 0.30 | **0.10** | Retain thematic tendency, cut gloss side effect |
| 18 LoRA #2 | `strength_model` | 0.40 | **0.20** | Halve fake-realism brightening |
| 5 Positive ① | text | "害羞脸红表情"; "柔和自然光，写实人像写真，细腻面料纹理" | "含蓄自然表情，淡妆，肤色自然不泛红"; added "柔和窗边侧光、自然皮肤质感、可见细微毛孔与汗毛、柔和漫反射、浅景深" | Remove blush bias, positively steer skin micro-texture |
| 6 Negative | text | generic quality negatives | appended waxy/oily/blush/over-smoothed terms + English equivalents | Explicitly suppress physical skin-material defects |
| 11 Positive ② | text | phone snapshot, high contrast, mixed indoor light | full replacement: soft window key light, low contrast, warm beige low saturation, soft highlight roll-off, light film grain, shallow DOF, 50mm prime, unretouched RAW look | Align lighting and color grading with target reference |

**Outcome**: confirmed by user visual inspection — oil sheen and excessive blush suppressed; window-light transition, fabric and skin micro-texture close to reference. Remaining slight smoothness on shoulder/leg area is attributed to the Turbo distilled base model ceiling.

### 6.4 Recommended A/B Verification Procedure

1. Right-click nodes 13 and 18 -> **Bypass**; run base model + new prompts + 16 steps. Establishes whether waxy skin originates in the base or in LoRAs.
2. Re-enable one LoRA at a time (node 18 at 0.20 first, then node 13 at 0.10), fixed seed for each comparison. If gloss reappears, reduce that LoRA by 0.05 or bypass it.
3. Fixed-seed step sweep across 12 / 16 / 20. 16 is the balance point; if 20 hardens the image, revert to 12.
4. Keep canvas at 832x1216. For RTX 3070 8 GB, add detail via a second pass (LatentUpscale + img2img denoise ~0.35), not by enlarging the base canvas or `batch_size`.

---

## 7. Constraints & Exclusions (Do Not Repeat These Mistakes)

| Anti-pattern | Why it fails here |
|---|---|
| Replacing CLIP with a higher-FP8-ratio Qwen3-4B | Ampere (3070) has no native FP8 Tensor Core; FP8 must be dequantized to BF16 plus scale unpack. FP8 share affects file size / VRAM, not inference speed. |
| Setting `CLIPLoader.device = cpu` | CLIP encoding runs once per prompt (< 1 s) and is not in the sampling loop. Measured no speedup. |
| Adding `--lowvram` launch flag | Forces UNET into layer-by-layer offload, typically slower than default `NORMAL_VRAM` on this setup. |
| Increasing `batch_size` | 8 GB VRAM with 5.8 GB UNET + 5.63 GB CLIP; queue multiple single-image jobs instead to amortize load overhead. |
| Reducing `steps` to fix a 3-minute render | Steps scale sampling linearly; environment fix reduced per-step cost ~4-5x without quality loss. 10 steps reverts to the original waxy baseline. |
| Piling on more skin-realism LoRAs | Base already contains baked LoRAs; additive gloss overshoots. Reduce strength or bypass before adding. |
| Blaming `pantyhose_fix_v2.safetensors` | File exists on disk but is not connected to any workflow node. |

**VRAM accounting**: UNET 5.8 GB + CLIP 5.63 GB + VAE 0.32 GB + LoRAs 0.92 GB = ~12.7 GB logical footprint on an 8 GB card. ComfyUI's `NORMAL_VRAM` manager offloads between models; once cu130 kernels are active, this is no longer the dominant time cost (~5 s model init per run, ~2.3-3.0 s/it sampling).

---

## 8. Standard Diagnostic Procedure (Reusable by AI)

```
STEP 1 — Read <helowode>/logs/comfyui.log
  Check: "pytorch version", "Found comfy_kitchen backend cuda: ... disabled",
         any "WARNING" / "PYTORCH CUDA VERSION BELOW 13.0"
  Check: "s/it" or "it/s" and "Prompt executed in X seconds"
  Decision: if disabled=True or per-step time > 5 s on INT8/FP8 model -> fix environment first.

STEP 2 — Verify three-layer alignment
  nvidia-smi (driver >= 580 for CUDA 13)
  .venv/Scripts/python.exe -c "import torch; print(torch.__version__, torch.version.cuda)"
  comfy_kitchen cuda backend disabled == False
  Note: RTX 3070 (Ampere) -> prefer INT8 quantized UNET; avoid FP8 UNET.

STEP 3 — Inspect model / LoRA load layer
  Confirm which LoRAs are actually connected (not merely present in models/loras).
  Check strength_model values and load order.
  Inspect safetensors __metadata__ for baked merges and quantization stats.

STEP 4 — Tune sampler only after 1-3 are clean
  Turbo distilled models: cfg <= 1.5, steps 12-18, euler / simple.
  Avoid steps <= 10 when micro-texture is a quality target.

STEP 5 — Tune prompts last
  Separate subject prompt from invariant style/lighting prompt (ConditioningConcat).
  Use explicit physical material negatives in both Chinese and English.
```

---

## 9. Task Template for Future AI Optimization Requests

When requesting further optimization, provide:

- **Target**: quality improvement / speed improvement / both, with a concrete reference image or measured timing.
- **Allowed change scope**: explicitly state whether environment, workflow JSON, prompt text, LoRA strengths, or sampler fields may be modified.
- **Preserve list**: node topology and link IDs; Node 11 lighting convention unless explicitly superseded; 832x1216 canvas for 8 GB VRAM; cu130 / driver 580.88 baseline.
- **Rollback expectation**: backup convention (`*.bak_cu126` for environment) or JSON diff report for workflow edits.
- **Acceptance criteria**: real ComfyUI generation with fixed seed A/B comparison, `comfyui.log` free of the targeted warnings, recorded `Prompt executed in X seconds` and `s/it`, plus user visual confirmation.

**Known open optimization lever (not yet applied)**: with 16 steps now at ~42.6 s, a fixed-seed comparison at 20 steps may yield finer skin micro-texture; revert to 16 if texture hardens. Optional post-processing chain without third-party nodes: `VAEDecode -> ImageScaleBy(1.0) -> ImageBlend` with 0.02-0.04 fine grain plus slight highlight/contrast compression and warm beige shift.
