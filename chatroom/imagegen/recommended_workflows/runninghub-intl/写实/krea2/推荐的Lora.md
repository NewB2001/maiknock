**Krea2 / FinePorn V6（VelvetMuse / PornMaster 系列）恋足向 LoRA 综合推荐**

**整理日期**：2026-12-31（更新：2027-01-01）  
**目标工作流**：RH线上运行的 Krea2 工作流（VelvetMuse_Krea2_TurboV4FP8 + qwen3vl CLIP + 现有 Age/Height/Detail 滑块等）  
**核心原则**：
- 优先**通用概念/质感类**，不锁死人物、姿势、场景（适合接入聊天 agent 的多变角色与场景）
- 写实摄影风格、东亚脸审美友好
- 热度较高、下载量/评价较好的主流选择，避开冷门小众
- 恋足（bare feet / soles / toes / pantyhose / stockings / hosiery texture）为核心，兼顾丝袜质感与脚部解剖稳定性；同时补充通用 NSFW 姿势丰富工具

> **重要提示**：Krea2 是独立架构，必须使用 **Krea 2 / Krea2-base** 训练的 LoRA。Anima / SDXL / Illustrious / Pony 等不兼容。现有工作流已有 Age/Height/Detail/Face 滑块，推荐的新 LoRA 可叠加使用，总权重建议控制在合理范围以免冲突。

---

### 一、核心恋足 / 脚部解剖与质感类（优先推荐）

这些是通用增强型，几乎不影响人物身份和姿势自由度，可常驻或按需加载。

| 推荐 LoRA             | 链接                                                         | 触发词 / 使用方式                                            | 建议权重          | 特点                                                         | 热度参考                   |
| --------------------- | ------------------------------------------------------------ | ------------------------------------------------------------ | ----------------- | ------------------------------------------------------------ | -------------------------- |
| **feet (krea2 v1.0)** | [civitai.com/models/2212718/feet](https://civitai.com/models/2212718/feet) | `zitfet` + feet / barefoot / soles / toes / toenail polish 等（也可无触发词） | 0.8–1.0           | 脚部解剖稳定性极高，几乎不破坏整体构图和人物，评论反馈极好（“加了就几乎不会出烂脚”）。通用性最强，适合常驻。 | 高（6k+ DL，评价非常正面） |
| **Krea 2 Feet v3.0**  | 搜索 “Krea 2 Feet”                                           | `krea_feet`                                                  | 0.7–1.0（可更高） | 专为 Krea2 训练的脚部概念，覆盖多种角度/姿势，裸足与脚底表现稳定。对 NSFW 场景也有帮助。 | 较高                       |
| **Asian Feet**        | 搜索 “Asian Feet Krea 2”                                     | `AsianFeetRK`                                                | 0.8–1.0           | 专门针对东亚/东南亚女性脚部特征（脚型、肤色、细节），与写实东亚脸高度匹配。 | 中高                       |
| **Feet in pantyhose** | [civitai.com/models/3017508/feet-in-pantyhose](https://civitai.com/models/3017508/feet-in-pantyhose) | 无强制触发词                                                 | 1.0–1.2           | 丝袜包裹的脚部特写与质感，尼龙纹理、缝线、脚趾形状表现好。   | 中                         |
| **soph_feet v2**      | [civitai.com/models/3005173/sophfeet-v2](https://civitai.com/models/3005173/sophfeet-v2) | 按页面提示                                                   | 0.8–1.0           | 脚底/细节/成熟感增强，姿势覆盖较广。                         | 中                         |

**使用建议**：主用 **feet (zitfet)** 作为底座稳定性增强，再按需叠加 Asian Feet 或 Feet in pantyhose。提示词中明确写 `bare feet, soles facing camera, detailed toes, natural foot anatomy` 等即可，无需强制特定姿势。

---

### 二、丝袜 / 连裤袜 / 质感增强类（恋足强相关）

| 推荐 LoRA                                                 | 链接                                                         | 触发词 / 使用方式                                    | 建议权重 | 特点                                                         | 热度参考 |
| --------------------------------------------------------- | ------------------------------------------------------------ | ---------------------------------------------------- | -------- | ------------------------------------------------------------ | -------- |
| **Krea 2 Pantyhose Done Right v3.0**                      | 搜索 “Krea 2 Pantyhose Done Right”                           | `pantyhose`（自然语言描述即可）                      | 0.7–0.9  | 解决 Krea2 常把 pantyhose 画成大腿袜/有 banding 的问题，真正全长无缝连裤袜质感优秀，兼容性好。 | 较高     |
| **Bandless Stocking and Garter for Krea 2**               | [civitai.com/models/2986484/bandless-stocking-and-garter-for-krea-2](https://civitai.com/models/2986484/bandless-stocking-and-garter-for-krea-2) | 无强制 / 描述 “bandless sheer thigh-high stockings”  | 0.6–1.2  | 无袜口松紧带的过膝袜/吊带袜概念，干净利落，对其他部分影响小。 | 中高     |
| **Shoes & Pantyhose-Cleavage 趾缝（Krea2 Stockings 版）** | [civitai.com/models/2812414](https://civitai.com/models/2812414/shoes-and-pantyhose-cleavage-krea-2-moss-zit) | HIGH HEELS / STOCKINGS / PANTYHOSE / TOE-CLEAVAGE 等 | 0.8–1.3  | 鞋与丝袜趾缝（toe cleavage）+ 丝袜质感增强，支持高跟鞋、平底、凉鞋、裸足搭配丝袜。版本多，选 Krea2 Stockings 相关。 | 高       |
| **NylonSocks**                                            | [civitai.com/models/2165010/nylonsocks](https://civitai.com/models/2165010/nylonsocks) | `nyl0ns0cks`                                         | ≈1.0     | 尼龙袜质感，支持肤色/灰色等，细节好。                        | 中       |
| **Colored pantyhose**                                     | [civitai.com/models/2996231/colored-pantyhose](https://civitai.com/models/2996231/colored-pantyhose) | `Class37_colored_pantyhose_k2`                       | 按测试   | 彩色连裤袜扩展。                                             | 中       |

**使用建议**：Pantyhose Done Right 作为基础丝袜修正，再叠加 Bandless 或 Toe-Cleavage 系列。提示词自由写颜色、透明度、光泽（sheer, glossy, matte, ultra sheer 等）。

---

### 三、特定动作 / 场景增强（按需，通用 NSFW 姿势 + 恋足互动）

这部分混合了**通用动态/性感姿势**与**恋足互动**，优先选择不锁死人物、热度较高的选项。动作类建议低权重按需启用，避免过度固定姿势。

| 推荐 LoRA                            | 链接                                                         | 触发词 / 使用方式                                            | 建议权重                | 特点                                                         | 备注                         |
| ------------------------------------ | ------------------------------------------------------------ | ------------------------------------------------------------ | ----------------------- | ------------------------------------------------------------ | ---------------------------- |
| **More Dynamic Poses (Krea2 版)**    | 搜索 “More Dynamic Poses Krea2” 或 civitai.com/models/2914130 | `PoseDaal`                                                   | 0.5–1.0（优先 0.6–0.8） | 大幅增加站姿变化、肢体不对称、自然动感与镜头角度，打破静态正面构图。通用性强，适合全身保留。 | 高热度，推荐首选通用姿势增强 |
| **Lovely Pose + Sexy Body**          | [civitai.com/models/3053497/lovely-pose-sexy-body](https://civitai.com/models/3053497/lovely-pose-sexy-body) | `dynamic pose`                                               | 0.7–1.0                 | 提升性感身体语言与优美姿势，同时增强身材表现。提示词指定姿势时它会尊重你的描述。 | 通用性感姿势                 |
| **Krea 2 Sex Positions（15 Poses）** | 搜索 “Krea 2 Sex Positions”                                  | 直接写体位名（missionary / doggy style / prone bone / spooning / reverse sitting 等） | 0.7–1.0                 | 专门训练常见性交体位，解决基础模型容易画错体位的问题。写实摄影风格。 | 实用 NSFW 体位工具           |
| **FootJob - KREA 2**                 | [civarchive.com/models/2990491](https://civarchive.com/models/2990491?modelVersionId=3391015) | `ftj0b`                                                      | 0.7–1.0                 | 写实足交姿势与交互，兼容性较好。提示词清晰描述脚的位置和动作效果更佳。 | **已补充准确链接**           |
| **[KREA 2] Footjob v1.0**            | [civarchive.com/models/2783955](https://civarchive.com/models/2783955?modelVersionId=3135759) | `F00TJ0B`                                                    | 1.0–2.5                 | 下载量较高，兼容性好，可叠加其他 LoRA，自由度较高。          | 更通用的足交备选             |
| **Krea2 FOOTJOB gotd (unbaked)**     | [civarchive.com/models/2980988](https://civarchive.com/models/2980988?modelVersionId=3379201) | `footjob penis`                                              | 0.3–1.2                 | 只训练脚+阴茎交互，对场景/服装/人物干扰少，更灵活。          | 干扰最小的通用足交           |
| **MagicCat Footjob**                 | 搜索 “MagicCat Footjob Krea 2”                               | `mc_footjob`                                                 | 0.7–1.0                 | 脚交特写（膝盖以下），有裸足与丝袜变体。                     | 与 PornMaster Turbo 兼容好   |
| **ShoePlay-Dangling**                | [civitai.com/models/2864235](https://civitai.com/models/2864235/krea2-lora-shoeplay-dangling) | `shoeplay_dangle`                                            | 0.6–1.0+                | 鞋子晃动/悬吊玩法。                                          | 较特定                       |
| **put on pantyhose pose**            | [civitai.com/models/3067186](https://civitai.com/models/3067186/put-on-pantyhose-pose) | 描述穿丝袜动作                                               | 按测试                  | 穿连裤袜过程姿势。                                           | 较特定                       |

**使用建议**：
- 通用姿势优先用 **More Dynamic Poses**（低权重）+ **Lovely Pose + Sexy Body**。
- 明确性交场景时再开 **Krea 2 Sex Positions**。
- 足交优先用 **FootJob - KREA 2（ftj0b）**，若发现对丝袜/裸足组合有干扰，可换成 **F00TJ0B** 或 **gotd** 版本。
- 提示词配合 `full body, from head to toe, complete figure` 保护全身构图。

---

### 四、辅助功能类（可与现有滑块叠加）

- **Long legs slider - Krea2**：拉长腿部比例，对恋足构图友好（权重 0–2，无触发词）。
- 现有工作流已有的 **PornMaster_Krea2_Age_Slider**、**Height_Slider**、**Detail_Background** 等可继续使用，恋足/姿势 LoRA 与它们兼容性通常较好。

---

### 五、胸型调节类（双向，兼顾大胸与小胸）

> **先说清楚边界**：LoRA 不会像 LLM 一样「自动检测提示词里的大小胸」，它只认「触发词 + 正负权重」「纯权重滑块」「参考图条件」三种方式。想做到「伊伊大胸、尔尔小胸自动切换」，需要上游麦麦在提示词优化阶段输出胸型档位，再由 API 按档位给同一个滑块 LoRA 赋不同正负值——判断力在 LLM，LoRA 只负责执行尺寸。

| 推荐 LoRA | 链接 | 触发词 / 使用方式 | 建议权重 | 特点 | 备注 |
| --------- | ---- | ----------------- | -------- | ---- | ---- |
| **PornMaster Breasts Slider Krea2 V1**（`PornMaster_Breasts_Slider_Krea2_V1.safetensors`） | [RH 官方页](https://www.runninghub.ai/model/public/2076599526287671297) | 触发词 `Large breasts` / `Small breasts` + 正负权重；作者注明「添加乳房相关描述会有帮助」 | 官方 `+15 ~ -10`（正变大、负变小；超 +10 可能串改角色脸，上限 +20）；**建议从小幅正负起步，别照抄上限** | 正权重变大、负权重变小，与 PornMaster 系列同源，RH 可直接挂载；是四个里最接近「提示词与方向配合」的方案 | **首推**。不能凭空生成胸部，必须配 NSFW LoRA 或 checkpoint 才生效（现有工作流已满足） |
| **Breast Size Slider V2 – Krea2**（Loraholic，`breast_size_v2_krea2_loraholic.safetensors`） | [civitai.com/models/2540187](https://civitai.com/models/2540187) | 无触发词，纯权重驱动 | 裸体 `-5 ~ +5`、穿衣 `-5 ~ +8` | 双向都**不把身体其他部位带胖**，V2 专门针对「一放大胸就把整个人变丰腴」的问题，避开身材曲线跑偏 | RH 实例列表未核实到，需自行确认云端是否已挂 |
| **Breast Size Slider \| Krea 2**（LichAI，`lich_breast_slider_v12.safetensors`） | [civarchive.com/models/3017145](https://civarchive.com/models/3017145) | 无触发词，不挑提示词语言 | `-1.0` 平胸/中性、`0` 基准、`1.0` 轻微、`2.0` 推荐甜点、`3.0` 极端 | 双向但幅度保守，仍在滑块范畴；官方推荐配 Krea2 Turbo 8 步 / CFG 1.0 | RH 未核实到；适合只要小幅调整的场景 |
| **Krea2 胸部大小控制 LoRA**（lrzjason） | [RH 官方页](https://www.runninghub.ai/zh-cn/model/public/2111119597491924994) | 靠参考图的**面积 → 尺寸、位置 → 位置、角度 → 倾斜、圆/椭圆 → 形状** | 按参考图六档面积：`flat 1.49% / small 2.94% / medium 3.22% / large 7.18% / huge 13.95% / gigantic 16.50%` | 唯一真正「不靠滑块决定一切」的方案，覆盖平胸到巨型且最精确，画幅变化不影响实际尺寸 | 需装 EditUtils 插件，且**提示词禁止写部位描述**（文字与条件图会互相打架）；改造量最大 |

**不建议用的单向款**：`KREA2 Boobs Size LoRA`（TJ，触发词 `boobs`，0.3–1.0 只变大且高权重带脱衣倾向）、`Krea 2 Breast Shape LoRA A/B`、`Huge Boobs`、`Big Tits Small Nipples`、`PornMaster_krea2_Flat_chest_&_Innie_pussy_V2`（只稳定平胸/小胸 + 特定局部结构）——都不符合「一个方案同时管大小胸」。

**使用建议**：
- 最小改动：挂 **PornMaster Breasts Slider Krea2 V1**，让主体描述里的 `large breasts` / `small breasts` 与权重正负同向，不加任何新节点。
- 担心放大时把整体身材带胖，换 **Loraholic V2**；要彻底摆脱单一滑块，用 **lrzjason** 参考图面积控制。
- **别和「身材曲线设定词」混为一谈**：实测会把写实 Krea2 带向动漫/半写实的是 `voluptuous / curvy / pronounced waist-to-hip curve / rounded hips / fleshy thighs` 这一组整体曲线词；`large breasts` / `small breasts` 作为局部尺寸触发词不写那组词，不会复现动漫化。

---

### 六、综合使用建议

**推荐常驻组合（通用恋足 + 轻度姿势底座）**：
1. feet (zitfet) @ 0.9–1.0
2. Krea 2 Pantyhose Done Right @ 0.7–0.85
3. More Dynamic Poses @ 0.5–0.7（可选常驻，增加姿势多样性）
4. （可选）Asian Feet 或 Feet in pantyhose @ 0.6–0.8
5. 现有 Age/Height/Detail 滑块按需

**提示词重点（正面）**：
- 脚部：`detailed feet, natural foot anatomy, soles, toes, toenails, foot focus, bare feet` 或 `sheer pantyhose, nylon texture, glossy sheen`
- 姿势保护：`full body, from head to toe, complete figure, head fully visible, feet visible`
- 写实：`photorealistic, natural skin texture, realistic lighting`

**负向可加**：`extra toes, missing toes, fused toes, deformed feet, bad anatomy, blurry feet, plastic skin`

**采样参考**（配合你的工作流）：
- 继续使用现有 euler + simple、steps 15、CFG 1.5 等 Turbo 设置即可。
- 复杂脚部/姿势细节时可适当提高 steps 或微调 denoise。

**权重与叠加原则**：
- 功能/质感类总权重尽量控制在 1.5–2.0 以内。
- 姿势/动作类单独加载、权重偏低。
- 多 LoRA 时优先保证脚部解剖正确，再叠加质感与姿势。

需要根据实测反馈继续调整，随时告诉我。