"""Exercise actual Poppler imports, previews and disk cache reclamation."""
from pathlib import Path
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


def trial(source, count):
    from core.pdf_studio import inspect_and_load_files, render_page_preview
    from PIL import Image

    with TemporaryDirectory(dir=source.parent) as tmp:
        directory = Path(tmp)
        start = time.perf_counter()
        pages = inspect_and_load_files([source], thumb_dir=directory)
        elapsed = time.perf_counter() - start
        assert [p.source_page for p in pages] == list(range(1, count + 1))
        assert all(Path(p.thumb_path).is_file() and p.thumb_data_url.startswith("niri-thumb://")
                   for p in pages)
        size = sum(p.stat().st_size for p in directory.iterdir())
        start = time.perf_counter()
        for page in (pages[0], pages[count // 2], pages[-1]):
            target = render_page_preview(page, directory / "preview.jpg")
            with Image.open(target) as image:
                image.verify()
        preview = time.perf_counter() - start
        assert len(list(directory.iterdir())) == count + 1
    assert not directory.exists()
    return elapsed, preview, size


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with TemporaryDirectory() as tmp:
        for count in (100, 500):
            source = Path(tmp) / "source.pdf"
            subprocess.run(["gs", "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite",
                            "-sPAPERSIZE=a4", f"-sOutputFile={source}", "-c",
                            f"/Helvetica findfont 28 scalefont setfont 1 1 {count} "
                            "{72 540 moveto 8 string cvs show showpage} for"], check=True)
            timings = [trial(source, count) for _ in range(3)]
            print(count, "pages, median import s / three previews s / thumbnail bytes",
                  [statistics.median(values) for values in zip(*timings)])


if __name__ == "__main__":
    main()
