<p align="center">
  <img src="assets/peelsprite-film-strip.png" alt="peelsprite" width="540" />
</p>

<p align="center">
  <strong>把绿幕 / 蓝幕 / 紫红幕 AI 视频，剥成可直接进游戏引擎的透明精灵表。</strong><br/>
  基于 <strong>MiniMax H3</strong> 实战打磨 · 兼容任意纯色幕 MP4（Wan / 可灵 / Veo / Seedance / Blender）<br/>
  简体中文 · <a href="README.en.md">English</a> · <a href="SKILL.md">Agent Skill</a> · <a href="LICENSE">MIT</a>
</p>

---

## 为什么做 `peelsprite`？

图片模型一次画 8–12 格连续动作容易僵硬跳帧；而 **MiniMax H3 FL2VA**（首帧 = 尾帧锁定）用 5 秒就能演出丝滑的步态、挥砍弧光和吐烟细节。`peelsprite` 负责把纯色幕**剥干净，同时保住角色自身的暗绿服装、绿眼睛与深色描边**：

- **外缘洪泛 + 严格封闭窄缝清理**：只清外部纯色幕和腿缝/臂缝/翅膀缝，不挖穿黑框内部的绿宝石、绿眼睛和暗绿衬衫（单测实证：黑框内 30×30 亮绿块 `900/900` 完整存活）。
- **像素 & 高清手绘 2D 双模式**：`--style pixel` 输出锐利二值透明像素精灵；`--style hd2d` 输出 8-bit 软边透明与全彩透明 WebP / APNG，绿幕上消散的薄烟也能去绿保灰。
- **跨动作等比锁高（`--ref-meta`）**：同一角色的步行、宽幅近战斩击、远程射击共用同一缩放比例与脚底基线，进游戏切换动作不再忽大忽小。
- **两遍 `ffmpeg` 流式直读**：代理分辨率内存寻无缝循环周期，仅精解码最终选中的帧，无全片 PNG 落盘；纯 Pillow 即可运行，装上可选 NumPy 自动提速（输出逐像素一致）。
- **引擎即用**：输出底边居中对齐 RGBA 精灵条、可选发光图（`--emissive-rgb`）、**Aseprite / Phaser JSON 图集**（零本机绝对路径）与黑白棋盘三底 QA 表。

---

## 效果演示

以下三套演示均由 **MiniMax H3 生图 + H3 Video FL2VA** 生成纯色幕原片，再经 `peelsprite` 直接剥离，覆盖 **绿幕 / 钴蓝幕 / 紫红幕** 与跨动作等比锁高。

### 1. 红机娘三件套（`512×512`，绿幕 + 青蓝幕，等比锁高）

<p align="center">
  <img src="assets/demo_mecha_walk.gif" width="240" alt="红机娘步行 512px 真透明" />
  <img src="assets/demo_mecha_melee.gif" width="240" alt="红机娘近战 512px 真透明" />
  <img src="assets/demo_mecha_shoot.gif" width="240" alt="红机娘射击 512px 真透明" />
</p>

### 2. 抽烟斑马三件套（`512×512`，绿幕保暗绿衬衫，等比锁高）

<p align="center">
  <img src="assets/demo_zebra_idle.gif" width="240" alt="抽烟斑马待机 512px 真透明" />
  <img src="assets/demo_zebra_walk.gif" width="240" alt="抽烟斑马移动 512px 真透明" />
  <img src="assets/demo_zebra_melee.gif" width="240" alt="抽烟斑马手杖近战 512px 真透明" />
</p>

### 3. 草地牛 & 奶龙（`512×512`，钴蓝幕 + 紫红幕）

<p align="center">
  <img src="assets/demo_cow_walk.gif" width="240" alt="草地牛钴蓝幕步行 512px 真透明" />
  <img src="assets/demo_nailong_run.gif" width="240" alt="奶龙紫红幕奔跑 512px 真透明" />
</p>

---

## 实测性能

以下均为真实 MiniMax H3 原片的单次端到端实测结果（纯 Pillow 与 NumPy 两套路径输出逐像素一致）：

| 实测片段 | 纯色幕 | 模式 / 尺寸 | 耗时（NumPy / 纯 Pillow） | 边缘残余溢色（`E≥16`） |
|---|---|---|---:|---:|
| 红机娘步行（12 帧自动寻周期） | 绿幕 `#00B140` | `pixel` · `512×512` | **3.13 秒** / 3.70 秒 | **`0`** / 151 万像素 |
| 抽烟斑马 720p 手绘（24 帧，暗绿衬衫 + 薄烟） | 绿幕 `#00B140` | `hd2d` · `680×680` | **5.99 秒** / 7.34 秒 | `12` / 249 万像素 |
| 草地牛行进（12 帧，深绿列车长帽） | 钴蓝幕 `#1C5CFF` | `pixel` · `512×512` | ~3.2 秒 | `9` / 135 万像素 |
| 奶龙奔跑（12 帧，绿眼 + 青蓝帽） | 紫红幕 `#FF00FF` | `pixel` · `512×512` | ~3.1 秒 | `28` / 116 万像素 |

---

## 快速上手

需要 Python 3.10+ 与系统 `ffmpeg`。

```bash
# 最简安装（仅依赖 Pillow）
pip install -e .

# 推荐安装（开启可选 NumPy 向量化加速，输出与纯 Pillow 逐像素一致）
pip install -e ".[fast]"
```

### 1. 自动寻找无缝循环周期（步行 / 奔跑）

```bash
peelsprite walk.mp4 out/walk \
  --prefix hero_walk \
  --style pixel \
  --mode walk \
  --size 512 \
  --frames 12
```

### 2. 跨动作等比锁高（先抽最宽的近战动作，其余动作复用其缩放比例）

```bash
# 第一步：先抽宽幅近战斩击，产出 melee_meta.json
peelsprite melee.mp4 out/melee --prefix hero_melee --style pixel --mode manual --start 45 --length 40 --frames 16 --size 512

# 第二步：步行 / 待机传入 --ref-meta，自动对齐到完全一致的人物身高与脚底基线
peelsprite walk.mp4 out/walk --prefix hero_walk --style pixel --mode walk --frames 12 --size 512 --ref-meta out/melee/hero_melee_meta.json
```

### 3. 提取 720p 高清手绘 2D 软透明精灵（含 WebP / APNG 与 Aseprite + Phaser 图集）

```bash
peelsprite idle_720p.mp4 out/idle \
  --prefix hero_idle \
  --style hd2d \
  --mode manual --start 0 --length 123 \
  --frames 24 \
  --size 680 \
  --atlas-format both
```

### 输出产物

- `<prefix>_<size>x<size>_rgba.png` — 统一底边居中对齐的 RGBA 精灵条
- `<prefix>_atlas.json`（及 `--atlas-format both` 时的 `<prefix>_phaser_atlas.json`）— 含逐帧时长与底边锚点的引擎图集
- `<prefix>_transparent.gif` / `_dark.gif` / `_light.gif`（`--style hd2d` 额外输出全彩 8-bit 透明 `_transparent.webp` 与 `_transparent_apng.png`）
- `<prefix>_qa_contact.png` — 棋盘格 + 纯白 + 纯黑三底验收表
- `<prefix>_meta.json` — 周期帧号、色幕漂移与残余溢色统计（不含本机绝对路径）

---

## MiniMax H3 拍片指南与 Agent Skill

完整的绿/蓝/紫红幕选色规则、FL2VA 首尾帧防串手提示词模板与 Agent 全自动执行流程，见 [SKILL.md](SKILL.md)。
（说明：`peelsprite` 不包含任何 AI 模型权重，仅做确定性视频后处理；若自行部署 MiniMax H3 本地权重，请遵守 MiniMax 官方对应地区许可条款。）

## 测试与许可

```bash
python3 -m unittest discover -s tests -v
```

MIT License — 详见 [LICENSE](LICENSE)。
