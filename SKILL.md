---
name: peelsprite
description: Turn a single character reference into game-ready transparent pixel-art or HD-2D sprite sheets using MiniMax H3 (or any chroma-key image-to-video model) plus the deterministic `peelsprite` CLI.
---

# peelsprite — Chroma-Key AI Video to Game Sprites

Use this skill when generating animated 2D game sprites (walk, run, idle, attack, cast, hover) from a character concept or reference image, or when peeling an existing green/blue/magenta-screen MP4 into transparent sprite sheets, GIF/WebP/APNG previews, and Aseprite/Phaser atlases.

## Core Workflow (4 Steps)

1. **Choose backdrop color (strict priority)**
   - **#1 Chroma Green (`#00B140`)** — default whenever the character has no bright pure green (achieves `2–5 / 255` backdrop stability across 124 frames on MiniMax H3).
   - **#2 Cobalt Blue (`#1C5CFF`)** — use when the character has bright green hair, armor, foliage, or energy FX.
   - **#3 Magenta (`#FF00FF`)** — fallback only when the character has both green and blue; watch for mid-clip hue drift on video models and rely on `--key-mode flat` over clean early spans.

2. **Generate a locked full-body keyframe matching video aspect ratio**
   - `960×544` for 544p video (supports up to `512×512` crisp sprites) or `1280×704` padded to `1280×720` for 720p HD-2D sprites.
   - Require: crisp dark outer outline, centered with generous headroom/foot margin, neutral upper-left studio light, solid flat backdrop with **no floor, no horizon, no cast shadows, no gradient, no vignette, no green light spill**.
   - **Visual gate**: inspect the keyframe before animating. Erase any stray detached props and ensure the subject never touches frame borders.

3. **Animate with First-Frame = Last-Frame Lock (`FL2VA`)**
   - Pass the exact same approved keyframe as BOTH `first_frame_id` and `last_frame_id` (5s → 124 frames / `5.17s` on MiniMax H3 Turbo 8).
   - **Prompt golden rules**:
     - Lock camera: *"completely static locked-off orthographic 2D camera, zero zoom, zero pan, zero shake, fixed scale and position"*.
     - Lock backdrop: *"perfectly solid, flat, unchanging chroma-key green background matching Picture 1 edge to edge, no floor, no horizon, no cast shadows, no gradient, no vignette, no concentric rings, no reflections, no color spill"*.
     - **Never introduce unseen props or limbs**: every weapon, cane, hat, or hand mentioned in the video prompt MUST already exist in Picture 1, or the model will sprout an extra hand/prop to satisfy both!
     - **Keep foley soft and understated**: heavy rhythmic stomps or explosions in `overall_soundscape` can induce concentric background pulse rings in audiovisual models. Keep `non_diegetic_music: N/A`.
     - **Opaque FX over green screen**: ask for crisp cel-shaded / solid-outlined slash arcs, fire rings, or smoke puffs rather than thin semi-transparent fog.

4. **Extract & verify with `peelsprite`**
   - Pixel-art auto-loop (walk/run):
     ```bash
     peelsprite clip.mp4 out/walk --prefix hero_walk --style pixel --mode walk --size 512 --frames 12
     ```
   - HD hand-painted 2D full cycle (soft 8-bit alpha + WebP/APNG + Aseprite/Phaser atlas):
     ```bash
     peelsprite clip_720p.mp4 out/idle --prefix hero_idle --style hd2d --mode manual --start 0 --length 123 --frames 24 --size 680 --atlas-format both
     ```
   - Attacks / casts (inspect an overview filmstrip first if needed, then pick clean windup → hit → recovery span with `--mode manual --key-mode flat --start S --length L`).
   - **Mandatory visual QA**: always inspect `<prefix>_qa_contact.png` (checkerboard, pure white, and pure black) before approving any sprite sheet. Check for interior color preservation, zero edge halo, smooth loop closure, and no extra limbs/props.
