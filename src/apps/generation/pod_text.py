import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


TEXT_MARKER_RE = re.compile(r'\bTEXT\s*[:：]\s*["“”\']([^"“”\']+)["“”\']', re.IGNORECASE)
ENGLISH_TEXT_RE = re.compile(r'^[A-Z0-9][A-Z0-9 &+\-!.]{1,27}[A-Z0-9!]$')


def extract_english_text_phrase(prompt: str) -> str:
    match = TEXT_MARKER_RE.search(prompt or '')
    if not match:
        return ''
    phrase = re.sub(r'\s+', ' ', match.group(1).strip().upper())
    if not ENGLISH_TEXT_RE.match(phrase):
        return ''
    if len(phrase.split()) > 4:
        return ''
    return phrase


def remove_text_marker(prompt: str) -> str:
    cleaned = TEXT_MARKER_RE.sub('', prompt or '')
    cleaned = re.sub(r'\s+', ' ', cleaned)
    cleaned = re.sub(r'\s+([,.;:])', r'\1', cleaned)
    return cleaned.strip(' ,.;:')


def _load_font(size: int):
    candidates = [
        Path('C:/Windows/Fonts/arialbd.ttf'),
        Path('C:/Windows/Fonts/arial.ttf'),
        Path('C:/Windows/Fonts/impact.ttf'),
    ]
    for path in candidates:
        if path.exists():
            return ImageFont.truetype(str(path), size=size)
    return ImageFont.load_default()


def render_text_overlay(image: Image.Image, phrase: str) -> Image.Image:
    if not phrase:
        return image
    base = image.convert('RGBA')
    overlay = Image.new('RGBA', base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    width, height = base.size
    max_width = int(width * 0.78)
    max_height = int(height * 0.16)
    font_size = max(16, int(height * 0.09))
    font = _load_font(font_size)
    while font_size > 14:
        bbox = draw.textbbox((0, 0), phrase, font=font, stroke_width=max(1, font_size // 18))
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        if text_w <= max_width and text_h <= max_height:
            break
        font_size -= 2
        font = _load_font(font_size)

    stroke = max(2, font_size // 12)
    bbox = draw.textbbox((0, 0), phrase, font=font, stroke_width=stroke)
    x = (width - (bbox[2] - bbox[0])) // 2
    y = int(height * 0.08)
    draw.text(
        (x, y),
        phrase,
        font=font,
        fill=(255, 255, 255, 255),
        stroke_width=stroke,
        stroke_fill=(20, 20, 20, 255),
    )
    return Image.alpha_composite(base, overlay)


def prepare_print_images_for_pod(provider, print_image: Image.Image, text_phrase: str = '') -> tuple[Image.Image, Image.Image | None]:
    transparent = None
    bg_result = provider.remove_print_background(print_image)
    if bg_result and bg_result.images:
        transparent = bg_result.images[0]
    if text_phrase and transparent:
        transparent = render_text_overlay(transparent, text_phrase)
        return transparent, transparent
    if text_phrase:
        return render_text_overlay(print_image, text_phrase), transparent
    return print_image, transparent
