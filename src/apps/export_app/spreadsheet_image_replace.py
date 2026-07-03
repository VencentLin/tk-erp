from collections import Counter
from dataclasses import asdict
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import re
from typing import Mapping
import uuid

import httpx
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from apps.export_app.tiktok_image_variants import reencode_image_variant
from apps.storage.easyimage import upload_image_bytes

TEMPLATE_SHEET_NAME = "Template"
DATA_START_ROW = 6
REPORT_DIR = Path(__file__).resolve().parents[3] / "src" / "reports" / "spreadsheet_image_replace"

KNOWN_IMAGE_HEADERS = {
    "main_image",
    "property_1_image",
    "size_chart",
    *{f"image_{index}" for index in range(2, 10)},
}


@dataclass(frozen=True)
class ImageColumn:
    index: int
    letter: str
    header: str
    label: str
    url_count: int


@dataclass(frozen=True)
class WorkbookImageScan:
    sheet_name: str
    columns: list[ImageColumn]
    url_counts: Mapping[str, int]

    @property
    def total_url_cells(self) -> int:
        return sum(self.url_counts.values())

    @property
    def unique_url_count(self) -> int:
        return len(self.url_counts)


@dataclass(frozen=True)
class SpreadsheetImageReplaceResult:
    output_path: Path
    output_filename: str
    total_url_cells: int
    unique_url_count: int
    replacement_count: int
    columns: list[dict]
    replacements: list[dict]


class SpreadsheetImageReplaceError(RuntimeError):
    def __init__(self, url: str, message: str):
        self.url = url
        super().__init__(f"{url}: {message}")


def scan_workbook_image_urls(workbook) -> WorkbookImageScan:
    if TEMPLATE_SHEET_NAME not in workbook.sheetnames:
        raise ValueError("Template sheet not found")

    sheet = workbook[TEMPLATE_SHEET_NAME]
    url_counts: Counter[str] = Counter()
    columns: list[ImageColumn] = []

    for column_index in range(1, sheet.max_column + 1):
        header = _cell_text(sheet.cell(row=1, column=column_index).value)
        label = _cell_text(sheet.cell(row=3, column=column_index).value)

        if not _is_image_column(header, label):
            continue

        column_urls = [
            value
            for value in (
                _cell_text(sheet.cell(row=row_index, column=column_index).value)
                for row_index in range(DATA_START_ROW, sheet.max_row + 1)
            )
            if _is_http_url(value)
        ]

        if not column_urls:
            continue

        url_counts.update(column_urls)
        columns.append(
            ImageColumn(
                index=column_index,
                letter=get_column_letter(column_index),
                header=header,
                label=label,
                url_count=len(column_urls),
            )
        )

    return WorkbookImageScan(
        sheet_name=TEMPLATE_SHEET_NAME,
        columns=columns,
        url_counts=dict(url_counts),
    )


def replace_workbook_image_urls(
    workbook,
    scan: WorkbookImageScan,
    replacement_map: Mapping[str, str],
) -> int:
    sheet = workbook[scan.sheet_name]
    replaced = 0

    for image_column in scan.columns:
        for row_index in range(DATA_START_ROW, sheet.max_row + 1):
            cell = sheet.cell(row=row_index, column=image_column.index)
            replacement = replacement_map.get(_cell_text(cell.value))
            if replacement is None:
                continue

            cell.value = replacement
            replaced += 1

    return replaced


def save_workbook_bytes(workbook) -> bytes:
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def build_replacement_map(scan: WorkbookImageScan) -> dict[str, str]:
    replacement_map = {}

    for url in scan.url_counts:
        try:
            nonce = uuid.uuid4().hex
            source_bytes = _download_image_bytes(url)
            encoded = reencode_image_variant(source_bytes, nonce)
            filename = f"spreadsheet-image-{nonce}.{encoded['extension']}"
            upload = upload_image_bytes(encoded["data"], filename, encoded["content_type"])
        except Exception as exc:
            raise SpreadsheetImageReplaceError(url, str(exc)) from exc

        replacement_map[url] = upload.url

    return replacement_map


def process_spreadsheet_image_replace(
    input_path,
    output_dir=None,
    original_filename: str = "spreadsheet.xlsx",
) -> SpreadsheetImageReplaceResult:
    workbook = load_workbook(input_path)
    scan = scan_workbook_image_urls(workbook)
    if scan.unique_url_count == 0:
        raise ValueError("No image URLs found in Template sheet")

    replacement_map = build_replacement_map(scan)
    replacement_count = replace_workbook_image_urls(workbook, scan, replacement_map)
    output_filename = _output_filename(original_filename)
    target_dir = Path(output_dir) if output_dir is not None else REPORT_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    output_path = target_dir / output_filename
    output_path.write_bytes(save_workbook_bytes(workbook))

    return SpreadsheetImageReplaceResult(
        output_path=output_path,
        output_filename=output_filename,
        total_url_cells=scan.total_url_cells,
        unique_url_count=scan.unique_url_count,
        replacement_count=replacement_count,
        columns=[asdict(column) for column in scan.columns],
        replacements=[
            {
                "source_url": source_url,
                "replacement_url": replacement_url,
                "count": scan.url_counts[source_url],
            }
            for source_url, replacement_url in replacement_map.items()
        ],
    )


def _download_image_bytes(url: str) -> bytes:
    response = httpx.get(url, timeout=60)
    response.raise_for_status()
    return response.content


def _safe_stem(filename: str) -> str:
    stem = Path(filename).stem
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    return safe or "spreadsheet"


def _output_filename(original_filename: str) -> str:
    return f"{_safe_stem(original_filename)}_image_replaced_{uuid.uuid4().hex[:8]}.xlsx"


def _cell_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _is_http_url(value: str) -> bool:
    return value.startswith(("http://", "https://"))


def _is_image_column(header: str, label: str) -> bool:
    if header in KNOWN_IMAGE_HEADERS:
        return True

    return _looks_image_related(header) or _looks_image_related(label)


def _looks_image_related(value: str) -> bool:
    normalized = value.lower().replace("-", "_").replace(" ", "_")
    tokens = normalized.split("_")

    return (
        "image" in tokens
        or "photo" in tokens
        or "picture" in tokens
        or "img" in tokens
        or normalized.endswith("_image")
        or normalized.startswith("image_")
    )
