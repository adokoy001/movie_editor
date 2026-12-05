"""Exercise the downloadable HTML directly with Chrome, FFmpeg and Python Playwright."""
import cmath
import math
import os
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                           *map(str, args)], capture_output=True, check=True).stdout


def make_video(path, colour, frequency, seconds):
    ffmpeg("-f", "lavfi", "-i", f"color=c={colour}:s=160x90:r=30:d={seconds}",
           "-f", "lavfi", "-i", f"sine=f={frequency}:duration={seconds}",
           "-c:v", "libx264", "-c:a", "aac", "-shortest", path)


def check_picture(path, at=0):
    pixels = ffmpeg("-ss", str(at), "-i", path, "-frames:v", "1", "-vf", "scale=8:8",
                    "-f", "rawvideo", "-pix_fmt", "rgb24", "-")
    assert len(pixels) == 8 * 8 * 3, (path.name, at, len(pixels))
    left = pixels[(4 * 8 + 1) * 3: (4 * 8 + 1) * 3 + 3]
    right = pixels[(4 * 8 + 6) * 3: (4 * 8 + 6) * 3 + 3]
    assert left[0] > 170 and left[2] < 65, (path.name, at, list(left))
    assert right[2] > 170 and right[0] < 65, (path.name, at, list(right))


def check_sound(path):
    raw = ffmpeg("-ss", "0.35", "-i", path, "-t", "0.2", "-vn", "-ac", "1",
                 "-ar", "48000", "-f", "s16le", "-")
    samples = struct.unpack(f"<{len(raw)//2}h", raw)
    def strength(hz):
        return abs(sum(v * cmath.exp(1j * math.tau * hz * i / 48000)
                       for i, v in enumerate(samples))) / len(samples)
    assert strength(440) > 200, "original audio is missing"
    assert strength(990) < 50, "secondary audio leaked into the mix"


def run(folder):
    primary, secondary = folder / "A.mp4", folder / "B.mp4"
    make_video(primary, "red", 440, 2)
    make_video(secondary, "blue", 990, 1)
    with sync_playwright() as pw:
        executable = os.environ.get("KOMA_CHROME") or shutil.which("google-chrome")
        browser = pw.chromium.launch(executable_path=executable,
                                     args=["--autoplay-policy=no-user-gesture-required",
                                           "--disable-background-timer-throttling"])
        page = browser.new_page(viewport={"width": 1280, "height": 800}, accept_downloads=True)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto((Path(__file__).resolve().parents[1] / "index.html").as_uri())

        expect(page.locator("#addFiles")).to_be_enabled()

        def show_field(selector):
            field = page.locator(selector)
            if not field.is_visible():
                group = page.locator("details").filter(has=field)
                group.locator("summary").click()
            return field

        page.locator("#visualFile").set_input_files(primary)
        expect(page.locator("#clipCount")).to_have_text("1 カット")
        page.locator("#overlayFile").set_input_files(secondary)
        expect(page.locator("#overlayAsset option:checked")).to_have_text("B.mp4")
        expect(page.locator("#clipCount")).to_have_text("1 カット")
        show_field("#layout").select_option("splitH")
        show_field("#fit").select_option("cover")
        title = show_field("#title")
        title.fill("ふたつの視点")
        title.press("Tab")
        expect(page.locator("#saveState")).to_have_text("この端末に自動保存済み")
        # A readonly transaction waits for the last queued autosave before reloading.
        page.evaluate("""() => new Promise((resolve, reject) => {
            const request = indexedDB.open("koma-editor-v1");
            request.onerror = () => reject(request.error);
            request.onsuccess = () => {
                const db = request.result;
                const tx = db.transaction("projects");
                tx.objectStore("projects").get("current");
                tx.oncomplete = () => { db.close(); resolve(); };
                tx.onabort = () => reject(tx.error);
            };
        })""")
        page.reload()
        expect(page.locator("#clipCount")).to_have_text("1 カット")
        expect(page.locator("#layout")).to_have_value("splitH")
        expect(page.locator("#title")).to_have_value("ふたつの視点")
        page.locator("#seek").evaluate("(e) => { e.value = 1.5; e.dispatchEvent(new Event('input')); }")

        with page.expect_download() as snapshot:
            page.locator("#snapshotPng").click()
        png = folder / "still.png"
        snapshot.value.save_as(png)
        check_picture(png)

        page.locator("#openExport").click()
        with page.expect_download() as captions:
            page.locator("#exportSrt").click()
        srt = folder / "timeline.srt"
        captions.value.save_as(srt)
        assert "00:00:00,000 --> 00:00:02,000\nふたつの視点" in srt.read_text(encoding="utf-8-sig")
        page.locator("#quality").select_option("480")
        assert page.locator("#format option").count() > 0, "no supported encoder in Chrome"
        page.locator("#startExport").click()
        expect(page.locator("#download")).to_be_visible(timeout=30000)
        with page.expect_download() as recording:
            page.locator("#download").click()
        output = folder / recording.value.suggested_filename
        recording.value.save_as(output)
        check_picture(output, .45)
        check_picture(output, 1.45)
        check_sound(output)
        assert not errors, errors
        browser.close()
        print("Single-file editor: restored a two-video edit; verified PNG, SRT, and video/audio output.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
