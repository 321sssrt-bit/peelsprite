"""Run with either Python + Pillow or Python + Pillow + NumPy. Requires ffmpeg."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

from peelsprite import cli as sprite


BG = (5, 208, 4)
GREEN = (40, 210, 40)
INK = (18, 18, 18)


class KeyingTests(unittest.TestCase):
    def test_sealed_green_and_slits(self):
        im = Image.new("RGB", (100, 100), BG)
        im.paste(INK, (19, 19, 82, 82))
        patch = (20, 20, 50, 50)
        im.paste(GREEN, patch)
        slits = [(53, 26, 54, 54), (60, 26, 64, 54)]
        for slit in slits:
            im.paste(BG, slit)
        for soft in (False, True):
            with self.subTest(soft=soft):
                keyed, _, _ = sprite.adaptive_chroma_key(im, soft_alpha=soft)
                self.assertEqual(keyed.crop(patch).getcolors(), [(900, GREEN + (255,))])
                for slit in slits:
                    self.assertIsNone(keyed.crop(slit).getbbox())
                self.assertEqual(keyed.getpixel((19, 19)), INK + (255,))
                self.assertEqual(keyed.getpixel((0, 0))[3], 0)

    def test_area_limit_and_disabled_holes(self):
        im = Image.new("RGB", (100, 100), BG)
        im.paste(INK, (12, 12, 88, 88))
        im.paste(BG, (20, 20, 50, 50))
        im.paste(BG, (60, 30, 62, 70))
        for options, alpha in [({}, 0), ({"max_pocket_area_ratio": .005}, 255),
                               ({"enclosed_holes": False}, 255)]:
            fr = sprite.adaptive_chroma_key(im, **options)[0]
            self.assertEqual(fr.getpixel((30, 30))[3], 255)
            self.assertEqual(fr.getpixel((61, 50))[3], alpha)

    def test_ring_soft_fringe(self):
        im = video_frame(0)
        hard = sprite.outline_sealed_ring_key(im)[0]
        soft = sprite.outline_sealed_ring_key(im, soft_alpha=True)[0]
        self.assertEqual(sum(hard.getchannel("A").histogram()[1:255]), 0)
        self.assertGreater(sum(soft.getchannel("A").histogram()[1:255]), 0)
        self.assertTrue(0 < soft.getpixel((14, 15))[3] < 255)

    def test_bbox_specks_and_small_effect(self):
        im = Image.new("RGBA", (72, 72))
        im.paste("white", (18, 18, 50, 50))
        im.paste("white", (0, 0, 2, 1))
        im.putpixel((71, 71), (255,) * 4)
        for point in [(57, 10), (58, 11), (59, 12)]:
            im.putpixel(point, (255,) * 4)
        self.assertEqual(sprite.foreground_bbox(im), (18, 10, 60, 50))
        self.assertEqual(im.getpixel((0, 0))[3], 255)

    def test_emissive_before_despill_and_box(self):
        raw = Image.new("RGB", (12, 12), INK)
        raw.putpixel((4, 4), GREEN)
        keyed = raw.convert("RGBA")
        keyed.putpixel((4, 4), (40, 42, 40, 255))
        keyed.putpixel((2, 2), (0, 0, 0, 0))
        raw.putpixel((2, 2), GREEN)
        sprites, anchor = sprite.normalize_pixel_frames([keyed], target=10)
        mask = sprite.emissive_frame(raw, keyed, GREEN, 0)
        emission = sprite.normalize_emissive([mask], sprites, anchor, False)[0]
        self.assertEqual(emission.getbbox(), (4, 4, 5, 5))
        self.assertGreater(emission.getpixel((4, 4))[3], 0)
        self.assertGreater(emission.getpixel((4, 4))[1], 200)

    def test_timing(self):
        indices = sprite.sampled_indices(3, 10, 4)
        self.assertEqual(indices, [3, 5, 8, 11])
        self.assertEqual(sprite.frame_durations(indices, 13, 24), [83, 125, 125, 84])
        self.assertEqual(sprite.frame_durations(indices, 13, 24, 10), [80, 130, 120, 90])
        self.assertEqual(sprite.sampled_indices(5, 2, 12), [5, 6])
        self.assertEqual(sprite.frame_durations([5, 6], 7, 60, 10), [20, 10])

    def test_key_families_and_backend_equivalence(self):
        from unittest.mock import patch
        for bg in [BG, (8, 6, 221), (203, 5, 200), (8, 222, 220)]:
            im = Image.new("RGB", (64, 64), bg)
            im.paste(tuple(30 + c // 3 for c in bg), (14, 14, 49, 49))
            im.paste(INK, (15, 15, 48, 48))
            def evaluate():
                keyed, color, mad = sprite.adaptive_chroma_key(im, soft_alpha=True)
                qa = sprite.measure_edge_spill([keyed], sprite.classify_key_family(color)[0])
                return keyed.tobytes(), color, mad, qa
            result = evaluate()
            self.assertEqual(result[1], bg)
            self.assertEqual(result[3]["edge_e16"], 0)
            if sprite.HAS_NUMPY:
                with patch.object(sprite, "HAS_NUMPY", False):
                    self.assertEqual(result, evaluate())


def video_frame(i):
    im = Image.new("RGB", (64, 64), BG)
    im.paste((0, 0, 220), (0, 0, 8, 8))  # Vary border samples for auto-ring.
    im.paste((48, 87, 48), (14, 14, 50, 50))
    im.paste((185, 48, 30), (15, 15, 49, 49))
    im.paste((250, 250, 250), (18 + i, 21, 22 + i, 28))
    return im


class CommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.video = cls.root / "sample video.mkv"
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", "64x64", "-r", "24", "-i", "pipe:0", "-c:v", "ffv1",
            "-pix_fmt", "bgr0", str(cls.video),
        ], input=b"".join(video_frame(i).tobytes() for i in range(10)), check=True)

    def run_cli(self, name, *args, success=True):
        out = self.root / name
        result = subprocess.run([
            sys.executable, "-B", sprite.__file__, str(self.video), str(out),
            "--size", "48", "--frames", "4", *args,
        ], capture_output=True, text=True)
        if not success:
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        meta = json.loads((out / "sprite_meta.json").read_text())
        self.assertEqual(meta, json.loads(result.stdout))
        self.assertEqual(meta["source_video"], self.video.name)
        self.assertNotIn(str(self.root), json.dumps(meta))
        for filename in meta["outputs"].values():
            if filename is not None:
                self.assertEqual(Path(filename).name, filename)
                self.assertTrue((out / filename).is_file())
        return out, meta

    def test_invalid_manual(self):
        for flag in ("--start", "--length"):
            self.assertIn("both --start and --length", self.run_cli("partial", flag, "2", success=False))
        self.assertIn("exceeds", self.run_cli("late", "--start", "1", "--length", "10", success=False))

    def test_end_boundary_atlases_and_preview_timing(self):
        out, meta = self.run_cli(
            "both", "--mode", "manual", "--start", "0", "--length", "10", "--columns", "2",
            "--key-mode", "ring", "--style", "hd2d", "--atlas-format", "both",
            "--emissive-rgb", "250,250,250", "--emissive-tol", "0",
        )
        self.assertEqual(meta["cycle"]["source_frame_indices"], [0, 2, 5, 8])
        self.assertEqual(meta["cycle"]["frame_durations_ms"], [83, 125, 125, 84])
        with Image.open(out / meta["outputs"]["rgba_sheet"]) as sheet:
            self.assertGreater(sum(sheet.getchannel("A").histogram()[1:255]), 0)
        with Image.open(out / meta["outputs"]["emissive_sheet"]) as sheet:
            self.assertIsNotNone(sheet.getbbox())
        for name in ("sprite_atlas.json", "sprite_phaser_atlas.json"):
            atlas = json.loads((out / name).read_text())
            self.assertEqual(atlas["meta"]["image"], meta["outputs"]["rgba_sheet"])
            self.assertEqual(atlas["meta"]["size"], {"w": 96, "h": 96})
            frames = list(atlas["frames"].values())
            self.assertEqual(frames[3]["frame"], {"x": 48, "y": 48, "w": 48, "h": 48})
            self.assertEqual([f["duration"] for f in frames], [83, 125, 125, 84])
            if "phaser" in name:
                self.assertEqual(frames[0]["pivot"], {"x": .5, "y": 1.})
            else:
                self.assertEqual(atlas["meta"]["frameTags"][0]["to"], 3)
                pivot = atlas["meta"]["slices"][0]["keys"][0]["pivot"]
                self.assertEqual(pivot, {"x": 24, "y": 48})
        for key in ("transparent_gif", "dark_gif", "light_gif", "transparent_webp", "transparent_apng"):
            with self.subTest(key=key), Image.open(out / meta["outputs"][key]) as anim:
                durations = []
                for i in range(anim.n_frames):
                    anim.seek(i)
                    anim.load()
                    durations.append(anim.info["duration"])
                expected = [80, 130, 120, 90] if key.endswith("gif") else [83, 125, 125, 84]
                self.assertEqual(durations, expected)

    def test_short_manual_and_atlas_options(self):
        for fmt in ("aseprite", "phaser", "none"):
            options = [] if fmt == "aseprite" else ["--atlas-format", fmt]
            out, meta = self.run_cli(fmt, "--start", "8", "--length", "2", *options)
            self.assertEqual(meta["cycle"]["source_frame_indices"], [8, 9])
            self.assertEqual(meta["grid"]["frames"], 2)
            self.assertEqual((out / "sprite_atlas.json").exists(), fmt != "none")
            if fmt != "none":
                self.assertEqual(meta["outputs"][fmt + "_atlas"], "sprite_atlas.json")

    def test_auto_ring_soft_alpha(self):
        out, meta = self.run_cli("auto", "--start", "2", "--length", "6", "--style", "hd2d")
        self.assertEqual(meta["background_drift"]["key_mode_used"], "ring")
        with Image.open(out / meta["outputs"]["rgba_sheet"]) as sheet:
            self.assertGreater(sum(sheet.getchannel("A").histogram()[1:255]), 0)

    def test_selected_raw_frames(self):
        selected = list(sprite.decode_frames(str(self.video), (64, 64), [1, 5, 9]))
        self.assertEqual([im.tobytes() for im in selected], [video_frame(i).tobytes() for i in (1, 5, 9)])
        proxies = list(sprite.decode_frames(str(self.video), (24, 24)))
        self.assertEqual([im.size for im in proxies], [(24, 24)] * 10)

    def test_single_frame(self):
        _, meta = self.run_cli("one", "--start", "9", "--length", "1", "--style", "hd2d")
        self.assertEqual(meta["cycle"]["frame_durations_ms"], [42])

    def test_ref_meta_scale_lock(self):
        out_ref, meta_ref = self.run_cli("ref", "--start", "0", "--length", "2", "--fixed-scale", "0.5")
        self.assertAlmostEqual(meta_ref["anchor"]["scale"], 0.5, places=4)
        _, meta_locked = self.run_cli("locked", "--start", "0", "--length", "2", "--ref-meta", str(out_ref / "sprite_meta.json"))
        self.assertAlmostEqual(meta_locked["anchor"]["scale"], 0.5, places=4)
        self.assertEqual(meta_locked["anchor"]["scaled_size"], meta_ref["anchor"]["scaled_size"])


if __name__ == "__main__":
    unittest.main()
