<p align="center">
  <img src="assets/peelsprite-film-strip.png" alt="peelsprite" width="540" />
</p>

<p align="center">
  <strong>Peel chroma-key AI videos into game-ready transparent sprite sheets.</strong><br/>
  Built &amp; battle-tested with <strong>MiniMax H3</strong> · Works with any chroma-key MP4 (Wan, Kling, Veo, Seedance, Blender)<br/>
  <a href="README.md">简体中文</a> · English · <a href="SKILL.md">Agent Skill</a> · <a href="LICENSE">MIT</a>
</p>

---

## Why `peelsprite`?

Image models drift across multi-frame sprite grids, while **MiniMax H3 FL2VA** (first-frame = last-frame lock) delivers fluid gaits, weapon arcs, and smoke in 5 seconds. `peelsprite` peels the chroma backdrop cleanly while **preserving dark ink outlines, green eyes, gems, and muted-green clothing**:

- **Border-seeded flood-fill + true enclosed-slit cleanup** — clears tight arm/leg/wing gaps without deleting interior green features (verified: 900/900 intact on sealed 30×30 green interiors).
- **Pixel & HD-2D styles in one CLI** — crisp binary `--style pixel` and 8-bit soft-alpha `--style hd2d` (full-color transparent WebP & APNG, even despilling fading smoke over green screen).
- **Cross-action scale lock (`--ref-meta`)** — keeps character body height and foot baseline identical across narrow walks and wide weapon slashes.
- **Two-pass streaming `ffmpeg` I/O** — proxy-scale cycle search in memory, full-res decode only on selected frames, zero temp PNG disk dump, optional NumPy fast-path (bit-for-bit identical to pure Pillow).
- **Engine-ready output** — bottom-center anchored RGBA strips, optional emissive maps, portable **Aseprite / Phaser JSON atlases**, and tri-background QA contact sheets.

---

## Showcase

All three sets below were generated with **MiniMax H3 Image + H3 Video FL2VA** and extracted directly with `peelsprite`, covering **green, cobalt-blue, and magenta** keys with cross-action scale locking.

### 1. Red Mecha Trio (`512×512`, green + cyan-blue keys, scale-locked)

<p align="center">
  <img src="assets/demo_mecha_walk.gif" width="240" alt="Mecha Walk 512px" />
  <img src="assets/demo_mecha_melee.gif" width="240" alt="Mecha Melee 512px" />
  <img src="assets/demo_mecha_shoot.gif" width="240" alt="Mecha Shoot 512px" />
</p>

### 2. Smoking Noir Zebra Trio (`512×512`, green key preserving sage shirt, scale-locked)

<p align="center">
  <img src="assets/demo_zebra_idle.gif" width="240" alt="Zebra Smoking Idle 512px" />
  <img src="assets/demo_zebra_walk.gif" width="240" alt="Zebra Walk 512px" />
  <img src="assets/demo_zebra_melee.gif" width="240" alt="Zebra Cane Melee 512px" />
</p>

### 3. Grass Cow & Nailong (`512×512`, cobalt-blue & magenta keys)

<p align="center">
  <img src="assets/demo_cow_walk.gif" width="240" alt="Cow Walk 512px" />
  <img src="assets/demo_nailong_run.gif" width="240" alt="Nailong Run 512px" />
</p>

---

## Measured Performance

Measured end-to-end on real MiniMax H3 clips (NumPy and pure-Pillow backends produce bit-for-bit identical RGBA sheets):

| Clip | Backdrop | Style / Size | Runtime (NumPy / Pure Pillow) | Edge Spill (`E≥16`) |
|---|---|---|---:|---:|
| Mecha Walk (12f auto-loop) | Green `#00B140` | `pixel` · `512×512` | **3.13 s** / 3.70 s | **`0`** / 1.51M px |
| Zebra 720p Hand-Painted (24f, muted-green shirt + smoke) | Green `#00B140` | `hd2d` · `680×680` | **5.99 s** / 7.34 s | `12` / 2.49M px |
| Grass Cow Walk (12f, dark-green conductor hat) | Cobalt Blue `#1C5CFF` | `pixel` · `512×512` | ~3.2 s | `9` / 1.35M px |
| Nailong Run (12f, green eyes + teal beanie) | Magenta `#FF00FF` | `pixel` · `512×512` | ~3.1 s | `28` / 1.16M px |

---

## Quick Start

```bash
pip install -e .          # Pure Pillow + ffmpeg
pip install -e ".[fast]"  # With optional NumPy fast-path
```

```bash
# 1. Extract widest action first (records anchor.scale in *_meta.json)
peelsprite melee.mp4 out/melee --prefix hero_melee --style pixel --mode manual --start 45 --length 40 --frames 16 --size 512

# 2. Lock walk/idle to identical character scale & foot baseline
peelsprite walk.mp4 out/walk --prefix hero_walk --style pixel --mode walk --frames 12 --size 512 --ref-meta out/melee/hero_melee_meta.json

# 3. 720p HD-2D soft-alpha extraction (WebP + APNG + Aseprite & Phaser atlases)
peelsprite idle_720p.mp4 out/idle --prefix hero_idle --style hd2d --mode manual --start 0 --length 123 --frames 24 --size 680 --atlas-format both
```

See [SKILL.md](SKILL.md) for the full MiniMax H3 chroma-key prompting playbook and agent workflow.
*(Note: `peelsprite` bundles zero AI model weights. If you run MiniMax H3 weights locally, follow MiniMax's model license for your region.)*

## Tests & License

```bash
python3 -m unittest discover -s tests -v
```

MIT License — see [LICENSE](LICENSE).
