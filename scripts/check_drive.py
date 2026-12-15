"""Offline Playwright test for progressively loaded Drive previews."""
import asyncio
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from PIL import Image
from playwright.async_api import async_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.config import GDriveConfig
from core.gdrive_pdf import GDriveDownloadWorker, PAGE

HTML = """<style>section {height:1300px}</style><body><script>
function append(color) {
    const node = document.createElement('section');
    node.className = 'PAGE_CLASS';
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 200;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = color;
    ctx.fillRect(0, 0, 200, 200);
    const img = new Image();
    img.src = canvas.toDataURL();
    node.append(img);
    document.body.append(node);
}
append('red');
setTimeout(() => {
    append('green');
    window.addEventListener('scroll', () => {
        if (scrollY > 900 && document.querySelectorAll('section').length === 2)
            append('blue');
    });
}, 850);
</script>""".replace("PAGE_CLASS", PAGE[1:])


async def check():
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        worker = GDriveDownloadWorker(lambda *_: None)
        async with async_playwright() as driver:
            browser = await driver.chromium.launch()

            class OfflineBrowser:
                async def new_page(self, **options):
                    page = await browser.new_page(**options)
                    await page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=HTML))
                    return page

            try:
                name, parts = await worker._read_pages(OfflineBrowser(), "offline", GDriveConfig(), Image, folder, "test")
            finally:
                await browser.close()
        result = worker._save(parts, folder, folder / name)
        subprocess.run(["pdftoppm", "-scale-to", "16", result["path"], folder / "page"], check=True)
        colors = []
        for path in sorted(folder.glob("page-*.ppm")):
            with Image.open(path) as img:
                pixel = img.getpixel((8, 8))
                colors.append(pixel.index(max(pixel)))
        assert colors == [0, 1, 2], colors
        print("Three pages in order, verified from the rendered PDF.")


if __name__ == "__main__":
    asyncio.run(check())
