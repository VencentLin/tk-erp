from collections import Counter
from dataclasses import dataclass
from io import BytesIO
from typing import Mapping

from openpyxl.utils import get_column_letter


TEMPLATE_SHEET_NAME = "Template"
DATA_START_ROW = 6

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
