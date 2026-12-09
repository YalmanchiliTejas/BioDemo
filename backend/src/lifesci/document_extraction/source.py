"""Validate original documents and render stable page images for OCR and review."""
from __future__ import annotations

from contextlib import closing
from io import BytesIO
from threading import Lock

import pypdfium2 as pdfium
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_BYTES = 12 * 1024 * 1024
MAX_PAGES = 30
MAX_PIXELS = 30_000_000
RENDER_EDGE = 1800
_pdf_lock = Lock()  # PDFium calls must be serialized, including document cleanup.


def inspect_source(data: bytes) -> tuple[str, int]:
    try:
        if data.startswith(b"%PDF-"):
            with _pdf_lock, closing(pdfium.PdfDocument(data)) as pdf:
                count = len(pdf)
            if not 1 <= count <= MAX_PAGES:
                raise ValueError(f"Select a PDF with 1–{MAX_PAGES} pages.")
            return "application/pdf", count
        with Image.open(BytesIO(data), formats=["PNG", "JPEG"]) as image:
            if image.width * image.height > MAX_PIXELS or getattr(image, "n_frames", 1) != 1:
                raise ValueError("Select a single image of at most 30 megapixels.")
            image.verify()
            return Image.MIME[image.format], 1
    except (pdfium.PdfiumError, UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise ValueError("Choose a readable PDF, PNG, or JPEG. Unlock protected PDFs before uploading.") from exc


def render_page(data: bytes, mime: str, number: int) -> bytes:
    if mime == "application/pdf":
        with _pdf_lock, closing(pdfium.PdfDocument(data)) as pdf:
            page = pdf[number - 1]
            try:
                bitmap = page.render(scale=RENDER_EDGE / max(page.get_size()))
                try:
                    image = bitmap.to_pil().convert("RGB")
                finally:
                    bitmap.close()
            finally:
                page.close()
    else:
        with Image.open(BytesIO(data)) as source:
            image = ImageOps.exif_transpose(source).convert("RGBA")
            background = Image.new("RGB", image.size, "white")
            background.paste(image, mask=image.getchannel("A"))
            image = background
        image.thumbnail((RENDER_EDGE, RENDER_EDGE))
    with BytesIO() as output:
        image.save(output, format="PNG")
        return output.getvalue()
