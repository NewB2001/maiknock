# Anima 底模 LoRA 综合推荐（Diving-Anima + One Obsession）

**整理日期**：2026-12-27（姿势部分已根据实测需求更新）  
**存放建议**：下载后放入 ComfyUI 的 `models/loras` 目录即可调用。

**覆盖底模**：
- [Diving-Anima](https://civitai.red/models/2723760/diving-anima)
- [One Obsession_Anima](https://civitai.red/models/2695493/one-obsessionanima)（推荐 v5.0）

> **重要提示**：Anima 是独立的 DiT 架构（基于 NVIDIA Cosmos），**必须使用 Anima 训练的 LoRA**。SDXL / Illustrious / Pony 等架构的 LoRA 无法直接兼容。  
> 部分模型页面同时提供 Moss 与 Anima 版本，请务必选择 **Anima-base** 版本。

---

## 一、通用功能类 LoRA（两个底模通用）

这些 LoRA 主要提升细节与控制力，对画风影响相对较小，可同时用于 Diving-Anima 和 One Obsession。

### 1. 丝袜质感增强（恋足向）

| 推荐 LoRA | 链接 | 触发词 / 使用方式 | 建议权重 | 特点 | 下载状态 |
|-----------|------|-------------------|----------|------|----------|
| **Moss/Anima-质感-冷白渐透丝袜** | [civitai.com/models/2849447](https://civitai.com/models/2849447/mossanima) | 触发词：`@cool color style`<br>辅助词：translucent thin stockings, delicate stocking fiber texture, soft silk-like sheen on stockings | 0.6–1.0<br>（多 LoRA 时 0.5–0.8） | 冷白渐透 + 大腿肌肤质感，恋足友好。**请选择 Anima-base-V1.0 版本**（页面同时有 Moss 版本） | 未下载 |
| **Real Hosiery Texture — Anima** | [civitai.com/models/3065617](https://civitai.com/models/3065617/real-hosiery-texture-anima) | 触发词：`real_hosiery_texture`<br>有多个颜色/透明度版本 | 约 0.8 | 真实尼龙质感、哑光/光泽、褶皱，保持动漫风格 | 未下载 |
| **Opacity Slider for Hosiery** | [civitai.com/models/2959442](https://civitai.com/models/2959442/concept-opacity-slider-for-hosiery-thigh-highs-pantyhose-tights) | 无触发词<br>负权重更透明，正权重更厚实 | -1.0 ~ +1.0 | 精确控制厚薄与透明度 | 未下载 |
| **Knit Socks - anima** | [civitai.com/models/268940](https://civitai.com/models/268940/knit-socks) | 触发词：`knit thighhighs` | 约 0.7 | 针织过膝袜质感补充 | 未下载 |

**使用建议**：主用 Moss 或 Real Hosiery 提升基础质感，再叠加 Opacity Slider 微调。提示词可自由写各种丝袜款式。

### 2. 年龄控制（熟女 ↔ 女青年）

| 推荐 LoRA | 链接 | 使用方式 | 建议权重 | 特点 | 下载状态 |
|-----------|------|----------|----------|------|----------|
| **Anima age slider - potent** | [civitai.com/models/2660486](https://civitai.com/models/2660486/anima-age-slider) | 正权重 → 变老<br>负权重 → 变年轻 | [-1, 1] 或 [0, 1.5] | 对构图风格影响较小，推荐优先尝试 | 未下载 |
| **Age Slider LoRA \| ANIMA**（ShedTheSkin） | [civitai.com/models/2715611](https://civitai.com/models/2715611/age-slider-lora-or-anima) | 无触发词 | -3 ~ +3 | 纠缠少，控制力较好 | 未下载 |
| **Delolifier Anima** | [civitai.com/models/2733143](https://civitai.com/models/2733143/delolifier-anima-age-slider) | 去除幼化倾向，推向成熟 | 最高可到 2 | 强化熟女/御姐气质时效果明显 | 未下载 |
| **age control 年齢操作** | [civitai.com/models/465603](https://civitai.com/models/465603/age-control) | 触发词：`mature female`、`young adult`、`aged up`、`aged down` 等 | 约 0.7 | 更依赖提示词的概念型控制 | 未下载 |

**使用建议**：日常以提示词为主（`mature female` / `young adult`），再叠加滑块微调。推黄漫时优先用正权重或 Delolifier。

### 3. 姿势增强（全身稳定优先）

> **重要更新**：原 Dynamic Poses Slider ANI 容易强推极端透视和机位，导致头部/脚部被裁切，**已降级为不推荐**。  
> 以下推荐以「柔和丰富肢体姿态、尽量保持全身入镜、头部完整」为目标。

| 推荐 LoRA | 链接 | 触发词 / 使用方式 | 建议权重 | 特点与适用 | 下载状态 |
|-----------|------|-------------------|----------|------------|----------|
| **More Dynamic Poses**（Anima 版） | [civitai.com/models/2914130](https://civitai.com/models/2914130/more-dynamic-poses) | 触发词：`PoseDaal` | **0.5 – 0.8**（优先偏低） | 增加站姿变化、肢体不对称和自然动感。权重超过 1.0 容易开始推极端机位，低权重时相对克制，适合全身保留 | 未下载 |
| **Dynamic pose (extpose)** | [civitai.com/models/2755697](https://civitai.com/models/2755697/dynamic-pose) | 触发词：`extpose` | **0.6 – 0.9** | 侧重身体扭转和肢体伸展，体积小（约17MB）。比 Slider 少强透视，建议配合 `full body` 使用 | 未下载 |
| **Feminine Forward Lean Pose** | [civitai.com/models/2882625](https://civitai.com/models/2882625/feminine-forward-lean-pose) | 触发词：`feminine_forwardlean_pose` | 0.7 – 1.0 | 专门做柔和前倾站姿 + 自然重心偏移，几乎不推透视，非常适合稳定全身构图 | 未下载 |
| **Female POV - anima** | [civitai.com/models/427349](https://civitai.com/models/427349/female-pov) | 相关触发词如 `female pov looking down her breasts` | 约 0.7 | 第一人称女性视角，特定 NSFW 场景可用 | 未下载 |


**使用建议（全身保护）**：
- 优先使用 **More Dynamic Poses**，权重从 **0.5～0.7** 起步测试。
- 提示词强制加入全身保护词：
  ```
  full body, from head to toe, complete figure, entire body visible, no cropping, head fully visible, feet visible
  ```
- 尽量避免 `from below`、`from above`、`dutch angle`、`low angle`、`high angle`、`extreme perspective` 等容易触发裁切的词。
- 如果需要更精确的姿势控制，可考虑 Anima-Control-Pose（骨架参考类），自己保证参考图是全身构图。

---

## 二、黄漫向 / 高涩度风格 LoRA（主要服务 One Obsession，也可试用于 Diving）

目标：主动往更涩、更黄漫方向推。风格 LoRA 建议权重 0.6–0.9，避免完全盖住底模。

| 推荐 LoRA | 链接 | 触发词 | 建议权重 | 特点与使用注意 | 下载状态 |
|-----------|------|--------|----------|----------------|----------|
| **Toratora style**（table_oH） | [civitai.com/models/3002003](https://civitai.com/models/3002003/toratora-stylemoss-anima) | `@ttaistyle` | 0.7–0.9 | 高光、皮肤细节、暗部更好，构图更灵活，黄漫倾向明显。可能有马赛克倾向，提示词加 `uncensored` 缓解。 | 未下载 |
| **LCR_STYLE**（table_oH） | [civitai.com/models/2988267](https://civitai.com/models/2988267/lcrstyle) 或 [civarchive](https://civarchive.com/models/2988267?modelVersionId=3388192) | `@LCRSTYLE` | 0.7–0.9 | 柔和光影 + 暖色皮肤，偏涩。建议配合光影提示词（soft daylight, warm ivory highlights, gentle shadows, warm skin）。 | 未下载 |
| **MUNJI style**（table_oH） | [civitai.com/models/3028532](https://civitai.com/models/3028532/munji-stylemossanimakr2) | `@muji_style` | 0.7–0.9 | 风格鲜明，涩度提升明显。 | 未下载 |
| **AniFrame**（table_oH） | [civitai.com/models/3048873](https://civitai.com/models/3048873/animamossaniframe-anime-through-the-lens) | `@anifr` | 0.7–0.9 | 镜头感、生活抓拍感、真实光照，整体更有欲望感。 | 未下载 |

**推荐组合（高涩度）**：
1. 主风格：Toratora 或 LCR_STYLE（0.7–0.85）
2. 质感：Moss 或 Real Hosiery（0.6–0.8）
3. 成熟度：Delolifier 或 Age Slider 正权重（0.8–1.5）
4. 姿势：More Dynamic Poses 或 Feminine Forward Lean（低权重）

**提示词重点**：
- 正面加：`uncensored`, `explicit`, `detailed skin`, `glossy skin`, `sweat`, `wet skin`
- 负向可加：`mosaic`, `censored`, `bar censor`（针对有马赛克倾向的风格 LoRA）

---

## 三、综合使用建议

### 采样参数参考
| 底模 | Sampler | CFG | Steps |
|------|----------|-----|--------|
| Diving-Anima | Euler a / er_sde | 3–5 | 20–30 |
| One Obsession | er_sde / Euler a | 3.5–5 | 25–35 |

### 权重与叠加原则
- 功能类（丝袜、年龄、姿势）可两边通用，权重相对宽松。
- 风格类（table_oH 系列）建议总权重控制在 1.2–1.4 以内。
- 姿势类优先使用低权重，配合 `full body` 等保护词，避免裁切。

---

以上为推荐清单，可按实际需求自行取舍。
