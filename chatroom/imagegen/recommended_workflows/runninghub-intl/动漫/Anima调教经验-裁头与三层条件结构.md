# Anima 使用说明：三层条件结构与防裁头规范

**基线工作流**：`Diving-Anima_v9_TypeB_Local.json`（与本文档同目录）

本说明配套该工作流使用。#5 / #6 / #11 三个文本节点分工明确，按下列规则填写提示词即可稳定获得全身入镜、面部完整的出图。

---

## 1. 环境基线（Diving-Anima_v9_TypeB_Local.json）

| 节点 | 字段 | 值 |
|---|---|---|
| #1 | 底模 UNET | `Diving-Anima_v9.0.safetensors`，`weight_dtype=default` |
| #2 | 文本编码器 CLIP | `qwen_3_06b_base.safetensors`，`type=stable_diffusion` |
| #3 | VAE | `qwen_image_vae.safetensors` |
| #4 | 采样 | 15 步 / CFG 2.0 / `euler_ancestral` / `simple`，denoise 1，seed `809069453871134` |
| #16 | 调度 | `ModelSamplingAuraFlow(shift=3.0, flow)` |
| #7 | 画布 | **768×1024**，batch=1 |
| #5 / #6 / #11 | 文本节点 | 原生 `CLIPTextEncode`，英文直通，无翻译插件 |
| #12 | 条件合并 | `#5 + #11` → KSampler positive；`#6` → negative |
| #21 | LoRA ① | `More Dynamic Poses - Anima Base_000001800.safetensors`，强度 0.25（启用） |
| #19 / #20 | LoRA 占位 | `anima_footRepair_v2.safetensors` 0.6、`age_slider000200.safetensors` -0.5（已 Bypass） |
| #10 | 输出 | WebP q85，文件名前缀 `DivingAnima` |

> LoRA 的启用、旁路与强度按需自行调整。

---

## 2. 三层条件结构

Anima 采用两段正面词经 `ConditioningCombine` 拼接 + 一段负面的结构，三个节点各司其职，**不得混写**：

| 层 | 节点 | 唯一职责 | 禁止写 |
|---|---|---|---|
| 主体层 | #5（`$prompt`，外部注入） | 是谁、长相、发型、体型、服装、姿态、场景、光 | 景别、机位、裁剪与否 |
| 镜头层 | #11 | 景别、构图锁定、画风、质感、光影基调 | 人物特征、年龄、身材、脸 |
| 负面层 | #6 | 画质缺陷、人体结构异常、内容污染、异画风、构图违规 | 本图姿势描述 |

**原理**：`CLIPTextEncode` 的两段正面条件是**拼接（concat）**，不是加权融合。两段语义同等进入模型，谁写得多、谁写得具体，谁就主导画面。主体段写满腿部，模型就会认定画面主体是腿。

**裁头与无面的成因**只有三条，三条同时到位才能消除：

1. **主体层没有头脸锚点**——全篇写丝袜、腿、脚，模型不认为画面需要分配像素给头。
2. **镜头层没有景别约束**——没有 `full body / head to toe`，等于把取景完全交给模型猜。
3. **画布方向与姿势冲突**——横向姿势（侧躺、横抱）放进竖幅画布，物理上装不下全身，模型只能竖切一段。

因此必须成套执行：主体层给出完整人物语义（含头脸锚点）、#11 锁定全身取景、#6 保留构图禁止词，缺任何一层，其余约束都会被稀释。

---

## 3. 负面词（#6）标准内容

基线文件 #6 的标准文本如下，直接沿用即可：

```
worst quality, low quality, blurry, jpeg artifacts, color shift, deformed, bad anatomy, extra limbs, extra fingers, missing fingers, bad hands, distorted face, duplicate figures, picture-in-picture, double exposure, split screen, collage, multiple people, messy lines, sketch lines, watermark, text, signature, watercolor, oil painting, painterly, photorealistic, 3d render,
cropped head, head out of frame, headless, face out of frame, upper body only, legs only, close-up, zoomed in, partial body
```

五类分工：

- **画质缺陷**：`worst quality, low quality, blurry, jpeg artifacts, color shift, messy lines, sketch lines`
- **人体结构与五官**：`deformed, bad anatomy, extra limbs, extra fingers, missing fingers, bad hands, distorted face, duplicate figures`
- **内容污染**：`picture-in-picture, double exposure, split screen, collage, multiple people, watermark, text, signature`
- **异画风排除**：`watercolor, oil painting, painterly, photorealistic, 3d render`
- **构图违规**：`cropped head, head out of frame, headless, face out of frame, upper body only, legs only, close-up, zoomed in, partial body`

仅当需要画局部特写时，删掉最后一行构图禁止词，其余不动。

---

## 4. 主体层（#5 / `$prompt`）怎么写

### 4.1 硬要求

**必须出现头脸语义**：脸 / 头发 / 表情 / 视线 / 头的位置，至少两个。

这不是构图指令，而是让模型知道「这个人是完整的」。缺了它，无论镜头层怎么写，头都会被裁掉或退化成占位体。

### 4.2 两种合法写法

以下内容均注入 #5 的 `$prompt`。

**写法 A：叙事句（推荐由聊天 agent 自动生成）**

```
A long-haired girl lies on her side on a dark velvet sofa, her head resting on the armrest,
her face turned toward the camera, eyes half-open, expression lazy and relaxed.
She wears a loose white slip dress, the hem gathered at her waist.
Her legs are bent naturally, cool-white ultra-thin stockings clinging to her calves
and showing a soft skin tone. Floor light falls from above at an angle,
leaving warm pools of light on her legs and the floor.
```

**写法 B：danbooru tag 串（适合角色 LoRA）**

```
h1n4t4, hinata hyuga, long dark blue hair, blunt bangs, pale lavender eyes, no pupils,
byakugan, fair skin, soft blush, large breasts, narrow waist, wide hips, thick thighs,
gentle expression, slightly parted lips
```

B 的 `gentle expression / slightly parted lips` 就是头脸锚点，不得删除。

### 4.3 禁止项

- 不写 `full body / medium shot / close-up` 等景别词（属于 #11）
- 不写 `head in frame / not cropped` 等裁切指令（属于 #6）
- 不写胸围、年龄、长相、画师人设等限定人物造型的内容到 #6 / #11（只在 #5）
- 腿部描写不超过全段 30%

---

## 5. 翻译插件：有害，禁止使用

翻译插件（如 `ChineseCLIPEncode` 一类）对这套工作流**有害**，不得启用：

| 危害 | 表现 | 实测 |
|---|---|---|
| 节点崩溃 | 主体词每轮动态生成，必然未命中缓存而触发联网；MyMemory 502 / 429 时整个节点抛 `RuntimeError`，全流程中断 | 重试 4 次后失败 |
| 额外耗时 | 命中缓存与未命中差距显著，等于每张都在赌第三方免费 API 的可用性 | 54.18s（命中） vs 67.76 / 69.31 / 70.99s（未命中），多花 13～17 秒 |

**正确做法**：#5 / #6 / #11 一律使用原生 `CLIPTextEncode` + 纯英文文本。`qwen_3_06b_base` 本身是 LLM 编码器，直接理解英文，翻译环节既多余又有风险；去掉后零网络依赖、零报错、省 13～17 秒。

---

## 6. 镜头层（#11）标准内容

基线文件 #11 的标准文本如下，前半段锁定全身取景，后半段锁定画风：

```
Full body shot. The girl must be completely visible from head to toe, her head and her feet are both inside the picture, with some space above and below. Camera pulled back, wide framing, nothing cropped.
masterpiece, best quality, high resolution, anime illustration, delicate line art, soft lighting, natural color palette, 1girl, rich details, soft cinematic lighting, clean cel shading, subtle bloom, detailed background lighting, warm ambient light
```

#11 只负责景别、构图与画风，不写人物特征、年龄、身材或五官。

---

## 7. 常见问题排查

1. **先看节点接线**：`#5 + #11` → positive，`#6` → negative。接线错位比提示词问题更常见。
2. **核对实际提交内容**：读 `ComfyUI-Shared\output` 最新 PNG 的 `info["prompt"]`，确认 UI 改动真的进了提交 JSON。
3. **核对编码输入**：`CLIPTextEncode` 无日志输出，靠 PNG metadata 核对实际送进模型的文本。
4. **出现裁头或无面**：依次确认 #5 是否有头脸锚点、#11 是否保留全身锁定、#6 是否保留构图禁止词、横向姿势是否改用横幅画布。
5. **改动方式**：一次只改一处，看是否复现或消除问题，禁止在失败版本上连续叠词。

---

## 8. 使用规则

1. **分层不越界**：#5（`$prompt`）不写景别，#11 不写人物特征，#6 不写姿势。
2. **公共节点不限定人物造型**：胸围、年龄、长相、画师人设只在 #5。
3. **三层同时到位**：主体头脸锚点 + #11 全身锁定 + #6 构图禁止词，缺一不可。
4. **禁用翻译插件**：#5 / #6 / #11 一律原生 `CLIPTextEncode` + 英文直通。
5. **画幅与姿势匹配**：横向姿势（侧躺、横抱）另开横幅画布，避免竖幅装不下全身。
6. **LoRA 按需调整**：基线启用 #21（0.25）、旁路 #19 / #20，改动前先记下原值。
