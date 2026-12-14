"""AI に送る前に、PDF・写真を送れる大きさ・形式に整える。

スマホで撮った議事録は、そのままでは大きすぎたり、向きが横のままだったり、
iPhone の HEIC 形式だったりするので、取り込む人が気にしなくて済むよう自動で直す。
元のファイルは手を加えずに保管し、ここで作るのは AI に送る分だけ。

Claude API の上限（1回の送信 32MB、画像1枚 5MB）に余裕をもって収める。
"""

import io

import pymupdf
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener()  # Pillow で HEIC（iPhone の写真形式）を開けるようにする

PDF_LIMIT = 18 * 1024 * 1024    # Base64 にすると約 1.33 倍になるので、32MB に収まるように
IMAGE_LIMIT = 3_500_000         # 画像1枚の上限（5MB）に余裕を持たせる
IMAGE_MAX_EDGE = 2400           # 長い辺のピクセル数。文字が読める大きさは保つ

# PDF を作り直すときの段階（解像度 dpi, JPEG の画質, 白黒にするか）。上から順に試す
PDF_STEPS = [(150, 75, False), (150, 70, True), (120, 60, True), (96, 50, True)]


class CompressError(ValueError):
    """小さくできない・開けないファイル。"""


def shrink_pdf(data: bytes) -> tuple[bytes, str]:
    """大きすぎる PDF を、各ページを画像にして作り直すことで小さくする。

    戻り値は（PDF, 何をしたかの説明）。上限に収まっていれば、そのまま返す。
    """
    if len(data) <= PDF_LIMIT:
        return data, ""
    try:
        source = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:  # PyMuPDF は壊れたファイルで様々な例外を出すのでまとめて扱う
        raise CompressError(f"PDF を開けませんでした（壊れている可能性）: {type(e).__name__}")
    if source.needs_pass:
        raise CompressError("パスワード付きの PDF は取り込めません。パスワードを外して保存し直してください")

    with source:
        for dpi, quality, gray in PDF_STEPS:
            out = pymupdf.open()
            for page in source:
                pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY if gray else pymupdf.csRGB)
                new_page = out.new_page(width=page.rect.width, height=page.rect.height)
                new_page.insert_image(new_page.rect, stream=pix.tobytes("jpeg", jpg_quality=quality))
            result = out.tobytes(garbage=3, deflate=True)
            out.close()
            if len(result) <= PDF_LIMIT:
                note = f"PDF を {_mb(len(data))} から {_mb(len(result))} に小さくしました（{dpi}dpi{'・白黒' if gray else ''}）"
                return result, note
        pages = source.page_count
    raise CompressError(f"ページ数が多すぎて小さくできません（{pages} ページ）。何回かに分けて取り込んでください")


def prepare_image(data: bytes) -> tuple[bytes, str, str]:
    """写真を、向きを直した JPEG にして、送れる大きさに収める。

    戻り値は（JPEG, "image/jpeg", 何をしたかの説明）。
    """
    try:
        image = Image.open(io.BytesIO(data))
        image = ImageOps.exif_transpose(image)  # スマホの写真の向き（回転情報）を反映する
    except Exception as e:  # 画像ライブラリの例外は形式ごとに違うのでまとめて扱う
        raise CompressError(f"画像を開けませんでした（壊れているか、対応していない形式）: {type(e).__name__}")
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")  # 透過 PNG などは JPEG にできないので変換する

    original_size = image.size
    for edge, quality in [(IMAGE_MAX_EDGE, 85), (IMAGE_MAX_EDGE, 70), (2000, 65), (1600, 60)]:
        resized = image.copy()
        resized.thumbnail((edge, edge))
        buffer = io.BytesIO()
        resized.save(buffer, "JPEG", quality=quality, optimize=True)
        if buffer.tell() <= IMAGE_LIMIT:
            note = ""
            if resized.size != original_size or len(data) > IMAGE_LIMIT:
                note = (f"写真を {original_size[0]}×{original_size[1]}（{_mb(len(data))}）から "
                        f"{resized.size[0]}×{resized.size[1]}（{_mb(buffer.tell())}）に小さくしました")
            return buffer.getvalue(), "image/jpeg", note
    raise CompressError("写真を小さくできませんでした")


def _mb(size: int) -> str:
    return f"{size / 1024 / 1024:.1f}MB"
