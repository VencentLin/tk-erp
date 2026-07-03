# Spreadsheet Image Dedup Replacement Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build an ERP page that uploads a TikTok/Lazada `.xlsx`, creates one new uploaded image variant per unique image URL, replaces every matching URL cell, and returns a downloadable workbook.

**Architecture:** Keep workbook/image logic in `apps.export_app.spreadsheet_image_replace` so it can be tested without dashboard views. Dashboard adds a new background task type, upload page, Celery task, and download route. Output workbooks are stored under `src/reports/spreadsheet_image_replace/` and exposed through the existing task `result_url`.

**Tech Stack:** Django, Celery, `openpyxl`, `httpx`, PIL/Pillow, existing `upload_image_bytes`, existing `reencode_image_variant`, Django `TestCase`/pytest.

---

## File Structure

- Create `src/apps/export_app/spreadsheet_image_replace.py`: workbook scanning, URL deduplication, image download/re-encode/upload, workbook save, and orchestration.
- Modify `src/apps/dashboard/models.py`: add `TYPE_SPREADSHEET_IMAGE_REPLACE` to `BackgroundTask`.
- Add migration `src/apps/dashboard/migrations/0009_add_spreadsheet_image_replace_task_type.py`: update `BackgroundTask.task_type` choices.
- Modify `src/apps/dashboard/tasks.py`: add Celery task wrapper `run_spreadsheet_image_replace_task`.
- Modify `src/apps/dashboard/views.py`: add upload page, enqueue helper, download view, and recent task filtering.
- Modify `src/apps/dashboard/urls.py`: add routes for upload page and result download.
- Modify `src/apps/dashboard/templates/dashboard/base.html`: add nav link near TikTok export records.
- Create `src/apps/dashboard/templates/dashboard/spreadsheet_image_replace.html`: upload form and recent tasks table.
- Modify `tests/test_background_tasks.py`: task type label coverage.
- Create `tests/test_spreadsheet_image_replace.py`: service, task, view, and download tests.

---

### Task 1: Workbook Service Scans Image URL Columns

**Files:**
- Create: `src/apps/export_app/spreadsheet_image_replace.py`
- Test: `tests/test_spreadsheet_image_replace.py`

- [ ] **Step 1: Write failing tests for column detection and URL deduplication**

Add this test file:

```python
import io
from pathlib import Path

import pytest
from django.test import TestCase
from openpyxl import Workbook, load_workbook


def build_listing_workbook():
    wb = Workbook()
    ws = wb.active
    ws.title = 'Template'
    headers = [
        'category', 'brand', 'product_name', 'product_description',
        'main_image', 'image_2', 'property_1_image', 'seller_sku',
        'size_chart', 'product_property/100157',
    ]
    labels = [
        'Category', 'Brand', 'Product Name', 'Product Description',
        'Main Product Image', 'Product Image 2', 'Primary variation image 1',
        'Seller SKU', 'Size Chart', 'Materials',
    ]
    ws.append(headers)
    ws.append(['V5.0.0'])
    ws.append(labels)
    ws.append(['Mandatory'])
    ws.append(['Description row'])
    ws.append([
        "Men's Tops/T-shirts", 'No brand', 'Product A', 'Description',
        'https://img.test/main-a.jpg', 'https://img.test/detail-a.jpg',
        'https://img.test/detail-a.jpg', 'SKU-A',
        'https://img.test/size-chart.jpg', 'Cotton',
    ])
    ws.append([
        "Men's Tops/T-shirts", 'No brand', 'Product B', 'Description',
        'https://img.test/main-a.jpg', '', '', 'SKU-B',
        'https://img.test/size-chart.jpg', 'Cotton',
    ])
    hidden = wb.create_sheet('HiddenAttr')
    hidden['A1'] = 'must stay'
    return wb


class TestSpreadsheetImageReplaceService(TestCase):
    def test_scan_finds_known_image_columns_including_size_chart(self):
        from apps.export_app.spreadsheet_image_replace import scan_workbook_image_urls

        wb = build_listing_workbook()
        scan = scan_workbook_image_urls(wb)

        self.assertEqual(scan.total_url_cells, 6)
        self.assertEqual(scan.unique_url_count, 3)
        self.assertEqual(
            [column.header for column in scan.columns],
            ['main_image', 'image_2', 'property_1_image', 'size_chart'],
        )
        self.assertEqual(scan.url_counts['https://img.test/main-a.jpg'], 2)
        self.assertEqual(scan.url_counts['https://img.test/detail-a.jpg'], 2)
        self.assertEqual(scan.url_counts['https://img.test/size-chart.jpg'], 2)

    def test_scan_requires_template_sheet(self):
        from apps.export_app.spreadsheet_image_replace import scan_workbook_image_urls

        wb = Workbook()
        wb.active.title = 'NotTemplate'

        with self.assertRaisesMessage(ValueError, 'Template sheet not found'):
            scan_workbook_image_urls(wb)
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_spreadsheet_image_replace.py -q
```

Expected: FAIL with `ModuleNotFoundError: No module named 'apps.export_app.spreadsheet_image_replace'`.

- [ ] **Step 3: Implement scan service**

Create `src/apps/export_app/spreadsheet_image_replace.py`:

```python
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Iterable


TEMPLATE_SHEET_NAME = 'Template'
DATA_START_ROW = 6
KNOWN_IMAGE_HEADERS = {
    'main_image',
    'image_2',
    'image_3',
    'image_4',
    'image_5',
    'image_6',
    'image_7',
    'image_8',
    'image_9',
    'property_1_image',
    'size_chart',
}
IMAGE_HEADER_TOKENS = ('image', 'img', 'size_chart')
IMAGE_LABEL_TOKENS = ('image', 'size chart')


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
    url_counts: Counter

    @property
    def total_url_cells(self):
        return sum(self.url_counts.values())

    @property
    def unique_url_count(self):
        return len(self.url_counts)


def _clean_cell(value):
    return str(value or '').strip()


def _is_url(value):
    text = _clean_cell(value)
    return text.startswith(('http://', 'https://'))


def _looks_image_column(header, label):
    header_text = _clean_cell(header).lower()
    label_text = _clean_cell(label).lower()
    if header_text in KNOWN_IMAGE_HEADERS:
        return True
    return (
        any(token in header_text for token in IMAGE_HEADER_TOKENS)
        or any(token in label_text for token in IMAGE_LABEL_TOKENS)
    )


def _column_letter(index):
    letters = ''
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def scan_workbook_image_urls(workbook) -> WorkbookImageScan:
    if TEMPLATE_SHEET_NAME not in workbook.sheetnames:
        raise ValueError('Template sheet not found')

    sheet = workbook[TEMPLATE_SHEET_NAME]
    headers = [_clean_cell(sheet.cell(1, col).value) for col in range(1, sheet.max_column + 1)]
    labels = [_clean_cell(sheet.cell(3, col).value) for col in range(1, sheet.max_column + 1)]
    columns = []
    url_counts = Counter()

    for col_index, header in enumerate(headers, start=1):
        label = labels[col_index - 1] if col_index <= len(labels) else ''
        if not _looks_image_column(header, label):
            continue

        column_urls = []
        for row_index in range(DATA_START_ROW, sheet.max_row + 1):
            value = sheet.cell(row_index, col_index).value
            if _is_url(value):
                column_urls.append(_clean_cell(value))

        if not column_urls:
            continue

        url_counts.update(column_urls)
        columns.append(ImageColumn(
            index=col_index,
            letter=_column_letter(col_index),
            header=header,
            label=label,
            url_count=len(column_urls),
        ))

    return WorkbookImageScan(
        sheet_name=TEMPLATE_SHEET_NAME,
        columns=columns,
        url_counts=url_counts,
    )
```

- [ ] **Step 4: Run tests to verify pass**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_spreadsheet_image_replace.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/apps/export_app/spreadsheet_image_replace.py tests/test_spreadsheet_image_replace.py
git commit -m "Add spreadsheet image URL scanner"
```

---

### Task 2: Service Replaces Duplicate URLs Once

**Files:**
- Modify: `src/apps/export_app/spreadsheet_image_replace.py`
- Test: `tests/test_spreadsheet_image_replace.py`

- [ ] **Step 1: Write failing tests for one-to-one replacement**

Append these tests to `TestSpreadsheetImageReplaceService`:

```python
    def test_replace_image_urls_reuses_one_new_url_for_duplicates(self):
        from apps.export_app.spreadsheet_image_replace import replace_workbook_image_urls, scan_workbook_image_urls

        wb = build_listing_workbook()
        scan = scan_workbook_image_urls(wb)
        mapping = {
            'https://img.test/main-a.jpg': 'https://cdn.test/new-main.jpg',
            'https://img.test/detail-a.jpg': 'https://cdn.test/new-detail.jpg',
            'https://img.test/size-chart.jpg': 'https://cdn.test/new-size.jpg',
        }

        replaced = replace_workbook_image_urls(wb, scan, mapping)

        ws = wb['Template']
        self.assertEqual(replaced, 6)
        self.assertEqual(ws['E6'].value, 'https://cdn.test/new-main.jpg')
        self.assertEqual(ws['E7'].value, 'https://cdn.test/new-main.jpg')
        self.assertEqual(ws['F6'].value, 'https://cdn.test/new-detail.jpg')
        self.assertEqual(ws['G6'].value, 'https://cdn.test/new-detail.jpg')
        self.assertEqual(ws['I6'].value, 'https://cdn.test/new-size.jpg')
        self.assertEqual(ws['I7'].value, 'https://cdn.test/new-size.jpg')
        self.assertEqual(ws['H6'].value, 'SKU-A')
        self.assertEqual(wb['HiddenAttr']['A1'].value, 'must stay')

    def test_save_workbook_bytes_preserves_other_sheets(self):
        from apps.export_app.spreadsheet_image_replace import save_workbook_bytes

        wb = build_listing_workbook()
        data = save_workbook_bytes(wb)
        loaded = load_workbook(io.BytesIO(data), data_only=False)

        self.assertIn('HiddenAttr', loaded.sheetnames)
        self.assertEqual(loaded['HiddenAttr']['A1'].value, 'must stay')
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_spreadsheet_image_replace.py -q
```

Expected: FAIL because `replace_workbook_image_urls` and `save_workbook_bytes` are not defined.

- [ ] **Step 3: Implement replacement helpers**

Append to `src/apps/export_app/spreadsheet_image_replace.py`:

```python
import io


def replace_workbook_image_urls(workbook, scan: WorkbookImageScan, replacement_map: dict[str, str]) -> int:
    sheet = workbook[scan.sheet_name]
    replaced = 0
    for column in scan.columns:
        for row_index in range(DATA_START_ROW, sheet.max_row + 1):
            cell = sheet.cell(row_index, column.index)
            original = _clean_cell(cell.value)
            new_url = replacement_map.get(original)
            if new_url:
                cell.value = new_url
                replaced += 1
    return replaced


def save_workbook_bytes(workbook) -> bytes:
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
```

- [ ] **Step 4: Run tests to verify pass**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_spreadsheet_image_replace.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/apps/export_app/spreadsheet_image_replace.py tests/test_spreadsheet_image_replace.py
git commit -m "Replace deduplicated spreadsheet image URLs"
```

---

### Task 3: Service Downloads, Re-Encodes, Uploads, and Writes Output

**Files:**
- Modify: `src/apps/export_app/spreadsheet_image_replace.py`
- Test: `tests/test_spreadsheet_image_replace.py`

- [ ] **Step 1: Write failing orchestration tests**

Add imports near the top of `tests/test_spreadsheet_image_replace.py`:

```python
from unittest.mock import patch
from apps.storage.easyimage import EasyImageUploadResult
```

Append tests:

```python
    def test_process_workbook_uploads_each_unique_url_once_and_writes_output(self):
        from apps.export_app.spreadsheet_image_replace import process_spreadsheet_image_replace

        input_path = self._write_temp_workbook('input.xlsx')
        output_dir = Path(self.tmpdir.name) / 'out'
        downloads = []
        uploads = []

        def fake_download(url):
            downloads.append(url)
            return b'original-image-bytes'

        def fake_reencode(data, nonce):
            return {
                'data': b'new-image-bytes-' + nonce.encode('ascii'),
                'content_type': 'image/jpeg',
                'extension': 'jpg',
                'sha256': nonce,
            }

        def fake_upload(data, filename, content_type):
            uploads.append((filename, content_type))
            return EasyImageUploadResult(
                url=f'https://cdn.test/{filename}',
                delete_url=f'https://cdn.test/delete/{filename}',
            )

        with patch('apps.export_app.spreadsheet_image_replace._download_image_bytes', side_effect=fake_download), \
             patch('apps.export_app.spreadsheet_image_replace.reencode_image_variant', side_effect=fake_reencode), \
             patch('apps.export_app.spreadsheet_image_replace.upload_image_bytes', side_effect=fake_upload):
            result = process_spreadsheet_image_replace(
                input_path=input_path,
                output_dir=output_dir,
                original_filename='sample.xlsx',
            )

        self.assertEqual(len(downloads), 3)
        self.assertEqual(len(uploads), 3)
        self.assertEqual(result.unique_url_count, 3)
        self.assertEqual(result.total_url_cells, 6)
        self.assertEqual(result.replacement_count, 6)
        self.assertTrue(result.output_path.exists())
        loaded = load_workbook(result.output_path)
        self.assertTrue(str(loaded['Template']['E6'].value).startswith('https://cdn.test/'))
        self.assertEqual(loaded['Template']['E6'].value, loaded['Template']['E7'].value)
        self.assertEqual(loaded['Template']['I6'].value, loaded['Template']['I7'].value)

    def test_process_workbook_reports_failing_url(self):
        from apps.export_app.spreadsheet_image_replace import SpreadsheetImageReplaceError, process_spreadsheet_image_replace

        input_path = self._write_temp_workbook('input.xlsx')

        with patch(
            'apps.export_app.spreadsheet_image_replace._download_image_bytes',
            side_effect=RuntimeError('download failed'),
        ):
            with self.assertRaises(SpreadsheetImageReplaceError) as raised:
                process_spreadsheet_image_replace(
                    input_path=input_path,
                    output_dir=Path(self.tmpdir.name) / 'out',
                    original_filename='sample.xlsx',
                )

        self.assertIn('https://img.test/', raised.exception.url)
        self.assertIn('download failed', str(raised.exception))
```

Add setup helpers inside `TestSpreadsheetImageReplaceService`:

```python
    def setUp(self):
        import tempfile
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmpdir.cleanup()

    def _write_temp_workbook(self, filename):
        path = Path(self.tmpdir.name) / filename
        build_listing_workbook().save(path)
        return path
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_spreadsheet_image_replace.py -q
```

Expected: FAIL because `process_spreadsheet_image_replace` and `SpreadsheetImageReplaceError` are not defined.

- [ ] **Step 3: Implement orchestration**

Update imports and append code in `src/apps/export_app/spreadsheet_image_replace.py`:

```python
import re
import uuid
from dataclasses import asdict
from pathlib import Path

import httpx
from openpyxl import load_workbook

from apps.export_app.tiktok_image_variants import reencode_image_variant
from apps.storage.easyimage import upload_image_bytes


REPORT_DIR = Path(__file__).resolve().parents[3] / 'reports' / 'spreadsheet_image_replace'


@dataclass(frozen=True)
class SpreadsheetImageReplaceResult:
    output_path: Path
    output_filename: str
    total_url_cells: int
    unique_url_count: int
    replacement_count: int
    columns: list[dict]
    replacements: dict[str, str]


class SpreadsheetImageReplaceError(RuntimeError):
    def __init__(self, url, message):
        self.url = url
        super().__init__(f'{url}: {message}')


def _download_image_bytes(url):
    response = httpx.get(url, timeout=60.0)
    response.raise_for_status()
    return response.content


def _safe_stem(filename):
    stem = Path(filename or 'spreadsheet').stem
    cleaned = re.sub(r'[^A-Za-z0-9._-]+', '_', stem).strip('._-')
    return cleaned or 'spreadsheet'


def _output_filename(original_filename):
    return f'{_safe_stem(original_filename)}_image_replaced_{uuid.uuid4().hex[:8]}.xlsx'


def build_replacement_map(scan: WorkbookImageScan) -> dict[str, str]:
    mapping = {}
    for url in scan.url_counts:
        try:
            nonce = uuid.uuid4().hex
            source_bytes = _download_image_bytes(url)
            encoded = reencode_image_variant(source_bytes, nonce)
            filename = f'spreadsheet-image-{nonce}.{encoded["extension"]}'
            upload = upload_image_bytes(encoded['data'], filename, encoded['content_type'])
            mapping[url] = upload.url
        except Exception as exc:
            raise SpreadsheetImageReplaceError(url, str(exc)) from exc
    return mapping


def process_spreadsheet_image_replace(input_path, output_dir=None, original_filename='spreadsheet.xlsx'):
    output_dir = Path(output_dir or REPORT_DIR)
    output_dir.mkdir(parents=True, exist_ok=True)

    workbook = load_workbook(input_path)
    scan = scan_workbook_image_urls(workbook)
    if scan.unique_url_count == 0:
        raise ValueError('No image URLs found in Template sheet')

    replacement_map = build_replacement_map(scan)
    replacement_count = replace_workbook_image_urls(workbook, scan, replacement_map)
    output_filename = _output_filename(original_filename)
    output_path = output_dir / output_filename
    output_path.write_bytes(save_workbook_bytes(workbook))

    return SpreadsheetImageReplaceResult(
        output_path=output_path,
        output_filename=output_filename,
        total_url_cells=scan.total_url_cells,
        unique_url_count=scan.unique_url_count,
        replacement_count=replacement_count,
        columns=[asdict(column) for column in scan.columns],
        replacements=replacement_map,
    )
```

- [ ] **Step 4: Run tests to verify pass**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_spreadsheet_image_replace.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/apps/export_app/spreadsheet_image_replace.py tests/test_spreadsheet_image_replace.py
git commit -m "Process spreadsheet image replacements"
```

---

### Task 4: Background Task Type and Celery Wrapper

**Files:**
- Modify: `src/apps/dashboard/models.py`
- Create: `src/apps/dashboard/migrations/0009_add_spreadsheet_image_replace_task_type.py`
- Modify: `src/apps/dashboard/tasks.py`
- Test: `tests/test_background_tasks.py`, `tests/test_spreadsheet_image_replace.py`

- [ ] **Step 1: Write failing task type and task runner tests**

In `tests/test_background_tasks.py`, update `test_background_task_percent_and_labels` with a second assertion block:

```python
        image_task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
            status=BackgroundTask.STATUS_PENDING,
            title='Spreadsheet image replacement',
            total=3,
        )
        self.assertEqual(image_task.task_type_label, '表格图片替换')
```

Append this test to `tests/test_spreadsheet_image_replace.py`:

```python
class TestSpreadsheetImageReplaceTask(TestCase):
    def setUp(self):
        import tempfile
        self.tmpdir = tempfile.TemporaryDirectory()
        self.input_path = Path(self.tmpdir.name) / 'input.xlsx'
        build_listing_workbook().save(self.input_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_task_marks_background_task_done_with_download_url(self):
        from apps.dashboard.models import BackgroundTask
        from apps.dashboard.tasks import run_spreadsheet_image_replace_task

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
            title='Replace images',
            total=3,
            metadata={'input_path': str(self.input_path), 'original_filename': 'input.xlsx'},
        )

        fake_result = type('Result', (), {
            'output_path': Path(self.tmpdir.name) / 'output.xlsx',
            'output_filename': 'output.xlsx',
            'total_url_cells': 6,
            'unique_url_count': 3,
            'replacement_count': 6,
            'columns': [{'header': 'main_image', 'url_count': 2}],
            'replacements': {'https://img.test/a.jpg': 'https://cdn.test/a.jpg'},
        })()
        fake_result.output_path.write_bytes(b'xlsx')

        with patch('apps.dashboard.tasks.process_spreadsheet_image_replace', return_value=fake_result):
            returned = run_spreadsheet_image_replace_task.run(task.id)

        self.assertEqual(returned, task.id)
        task.refresh_from_db()
        self.assertEqual(task.status, BackgroundTask.STATUS_DONE)
        self.assertEqual(task.completed, 3)
        self.assertEqual(task.result_url, f'/spreadsheet-image-replace/{task.id}/download/')
        self.assertEqual(task.metadata['output_path'], str(fake_result.output_path))
        self.assertEqual(task.metadata['replacement_count'], 6)

    def test_task_marks_background_task_failed(self):
        from apps.dashboard.models import BackgroundTask
        from apps.dashboard.tasks import run_spreadsheet_image_replace_task

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
            title='Replace images',
            total=3,
            metadata={'input_path': str(self.input_path), 'original_filename': 'input.xlsx'},
        )

        with patch('apps.dashboard.tasks.process_spreadsheet_image_replace', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                run_spreadsheet_image_replace_task.run(task.id)

        task.refresh_from_db()
        self.assertEqual(task.status, BackgroundTask.STATUS_FAILED)
        self.assertIn('boom', task.error_message)
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_background_tasks.py::TestBackgroundTaskModel::test_background_task_percent_and_labels tests/test_spreadsheet_image_replace.py::TestSpreadsheetImageReplaceTask -q
```

Expected: FAIL because `TYPE_SPREADSHEET_IMAGE_REPLACE` and `run_spreadsheet_image_replace_task` do not exist.

- [ ] **Step 3: Add task type and migration**

Modify `src/apps/dashboard/models.py`:

```python
    TYPE_SPREADSHEET_IMAGE_REPLACE = 'spreadsheet_image_replace'
```

Add it to `TASK_TYPE_CHOICES`:

```python
        (TYPE_SPREADSHEET_IMAGE_REPLACE, '表格图片替换'),
```

Create `src/apps/dashboard/migrations/0009_add_spreadsheet_image_replace_task_type.py`:

```python
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0008_add_image_asset_delete_task_type'),
    ]

    operations = [
        migrations.AlterField(
            model_name='backgroundtask',
            name='task_type',
            field=models.CharField(
                choices=[
                    ('product_generation', '产品生成'),
                    ('pod_generation', 'POD 生成'),
                    ('text_backfill', '文本补全'),
                    ('tiktok_export', 'TikTok 导出'),
                    ('tiktok_variant_refresh', 'TikTok 图片变体刷新'),
                    ('image_asset_upload', '图片素材上传'),
                    ('product_delete', 'Product delete'),
                    ('image_asset_delete', 'Image asset delete'),
                    ('spreadsheet_image_replace', '表格图片替换'),
                ],
                db_index=True,
                max_length=64,
            ),
        ),
    ]
```

- [ ] **Step 4: Add Celery task wrapper**

Modify `src/apps/dashboard/tasks.py`:

```python
from apps.export_app.spreadsheet_image_replace import process_spreadsheet_image_replace


@shared_task(time_limit=14400, soft_time_limit=14100)
def run_spreadsheet_image_replace_task(background_task_id):
    from apps.dashboard.background_tasks import mark_task_failed, mark_task_done, mark_task_running
    from apps.dashboard.models import BackgroundTask

    task = BackgroundTask.objects.get(id=background_task_id)
    metadata = dict(task.metadata or {})
    mark_task_running(task.id, current_step='正在处理表格图片')
    try:
        result = process_spreadsheet_image_replace(
            input_path=metadata['input_path'],
            original_filename=metadata.get('original_filename') or 'spreadsheet.xlsx',
        )
    except Exception as exc:
        mark_task_failed(task.id, str(exc))
        raise

    metadata.update({
        'output_path': str(result.output_path),
        'output_filename': result.output_filename,
        'matched_columns': result.columns,
        'total_url_cells': result.total_url_cells,
        'unique_url_count': result.unique_url_count,
        'replacement_count': result.replacement_count,
    })
    BackgroundTask.objects.filter(id=task.id).update(
        metadata=metadata,
        total=result.unique_url_count,
        completed=result.unique_url_count,
        failed_count=0,
    )
    mark_task_done(task.id, result_url=f'/spreadsheet-image-replace/{task.id}/download/')
    return task.id
```

- [ ] **Step 5: Run tests to verify pass**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_background_tasks.py::TestBackgroundTaskModel::test_background_task_percent_and_labels tests/test_spreadsheet_image_replace.py::TestSpreadsheetImageReplaceTask -q
```

Expected: PASS.

- [ ] **Step 6: Commit**

```powershell
git add src/apps/dashboard/models.py src/apps/dashboard/migrations/0009_add_spreadsheet_image_replace_task_type.py src/apps/dashboard/tasks.py tests/test_background_tasks.py tests/test_spreadsheet_image_replace.py
git commit -m "Add spreadsheet image replacement task"
```

---

### Task 5: Upload Page and Enqueue Flow

**Files:**
- Modify: `src/apps/dashboard/views.py`
- Modify: `src/apps/dashboard/urls.py`
- Create: `src/apps/dashboard/templates/dashboard/spreadsheet_image_replace.html`
- Test: `tests/test_spreadsheet_image_replace.py`

- [ ] **Step 1: Write failing view tests**

Append:

```python
class TestSpreadsheetImageReplaceViews(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        self.user = User.objects.create_superuser('admin', 'admin@test.com', 'test123')
        self.client.force_login(self.user)

    def _xlsx_upload(self):
        buffer = io.BytesIO()
        build_listing_workbook().save(buffer)
        buffer.seek(0)
        buffer.name = 'input.xlsx'
        return buffer

    def test_upload_page_renders(self):
        response = self.client.get('/spreadsheet-image-replace/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '表格图片替换')
        self.assertContains(response, 'xlsx')

    def test_post_upload_creates_background_task_and_dispatches(self):
        from apps.dashboard.models import BackgroundTask

        with patch('apps.dashboard.tasks.run_spreadsheet_image_replace_task') as mocked_task:
            mocked_task.delay.return_value.id = 'celery-123'
            response = self.client.post('/spreadsheet-image-replace/', {'file': self._xlsx_upload()})

        self.assertEqual(response.status_code, 302)
        task = BackgroundTask.objects.get(task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE)
        self.assertEqual(response['Location'], f'/tasks/{task.id}/')
        self.assertTrue(Path(task.metadata['input_path']).exists())
        self.assertEqual(task.metadata['original_filename'], 'input.xlsx')
        mocked_task.delay.assert_called_once_with(task.id)

    def test_post_upload_rejects_non_xlsx(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from apps.dashboard.models import BackgroundTask

        upload = SimpleUploadedFile('bad.txt', b'not xlsx', content_type='text/plain')
        response = self.client.post('/spreadsheet-image-replace/', {'file': upload})

        self.assertEqual(response.status_code, 302)
        self.assertFalse(BackgroundTask.objects.filter(task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE).exists())
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_spreadsheet_image_replace.py::TestSpreadsheetImageReplaceViews -q
```

Expected: FAIL with 404 or missing view.

- [ ] **Step 3: Add view helpers and view**

Add to `src/apps/dashboard/views.py` near TikTok export views:

```python
SPREADSHEET_IMAGE_REPLACE_INPUT_DIR = PROJECT_ROOT / 'src' / 'reports' / 'spreadsheet_image_replace' / 'inputs'


def _save_spreadsheet_replace_upload(uploaded_file):
    SPREADSHEET_IMAGE_REPLACE_INPUT_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r'[^A-Za-z0-9._-]+', '_', uploaded_file.name or 'spreadsheet.xlsx')
    path = SPREADSHEET_IMAGE_REPLACE_INPUT_DIR / f'{int(time.time())}_{random.randint(1000, 9999)}_{safe_name}'
    with path.open('wb') as fh:
        for chunk in uploaded_file.chunks():
            fh.write(chunk)
    return path


def _recent_spreadsheet_replace_tasks(user):
    qs = BackgroundTask.objects.filter(task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE)
    if not _user_can_filter_accounts(user):
        qs = qs.filter(created_by=user)
    return qs.order_by('-created_at')[:20]


@staff_required
def spreadsheet_image_replace(request):
    if request.method == 'POST':
        uploaded_file = request.FILES.get('file')
        if not uploaded_file or not uploaded_file.name.lower().endswith('.xlsx'):
            messages.error(request, '请选择 .xlsx 表格文件')
            return redirect('spreadsheet_image_replace')

        input_path = _save_spreadsheet_replace_upload(uploaded_file)
        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
            title=f'表格图片替换：{uploaded_file.name}',
            total=0,
            created_by=request.user if request.user.is_authenticated else None,
            metadata={
                'input_path': str(input_path),
                'original_filename': uploaded_file.name,
            },
        )
        from apps.dashboard.background_tasks import set_celery_task_id
        from apps.dashboard.tasks import run_spreadsheet_image_replace_task

        result = run_spreadsheet_image_replace_task.delay(task.id)
        set_celery_task_id(task.id, result.id)
        messages.success(request, '已提交表格图片替换任务')
        return redirect('background_task_detail', task_id=task.id)

    return render(request, 'dashboard/spreadsheet_image_replace.html', {
        'tasks': _recent_spreadsheet_replace_tasks(request.user),
    })
```

- [ ] **Step 4: Add URL**

Modify `src/apps/dashboard/urls.py`:

```python
    path('spreadsheet-image-replace/', views.spreadsheet_image_replace, name='spreadsheet_image_replace'),
```

- [ ] **Step 5: Add template**

Create `src/apps/dashboard/templates/dashboard/spreadsheet_image_replace.html`:

```html
{% extends "dashboard/base.html" %}

{% block title %}表格图片替换 - TK-ERP{% endblock %}

{% block content %}
<div class="topbar">
    <h5><i class="bi bi-file-earmark-spreadsheet"></i> 表格图片替换</h5>
    <div>
        <a href="{% url 'background_task_list' %}" class="btn btn-outline-secondary rounded-pill"><i class="bi bi-list-task"></i> 后台任务</a>
    </div>
</div>

<div class="row g-4">
    <div class="col-lg-5">
        <div class="card-table">
            <div class="card-header">
                <h6>上传 TikTok/Lazada 表格</h6>
            </div>
            <form method="post" enctype="multipart/form-data" class="p-4">
                {% csrf_token %}
                <div class="mb-3">
                    <label class="form-label">XLSX 文件</label>
                    <input type="file" name="file" accept=".xlsx" class="form-control" required>
                </div>
                <div class="text-muted small mb-3">
                    系统会对重复图片链接只生成一张新图，并替换表格中所有相同链接。
                </div>
                <button type="submit" class="btn btn-primary rounded-pill">
                    <i class="bi bi-cloud-upload"></i> 开始替换
                </button>
            </form>
        </div>
    </div>
    <div class="col-lg-7">
        <div class="card-table">
            <div class="card-header">
                <h6>最近任务</h6>
            </div>
            <table class="table table-hover align-middle mb-0">
                <thead>
                    <tr>
                        <th>任务</th>
                        <th>状态</th>
                        <th>进度</th>
                        <th class="text-end">操作</th>
                    </tr>
                </thead>
                <tbody>
                    {% for task in tasks %}
                    <tr>
                        <td>
                            <div class="fw-semibold">{{ task.title }}</div>
                            <div class="text-muted small">#{{ task.id }}</div>
                        </td>
                        <td><span class="badge {{ task.status_badge_class }}">{{ task.status_label }}</span></td>
                        <td>{{ task.done_count }}/{{ task.total }}</td>
                        <td class="text-end">
                            <a href="{% url 'background_task_detail' task.id %}" class="btn btn-sm btn-outline-primary"><i class="bi bi-eye"></i></a>
                            {% if task.result_url %}
                            <a href="{{ task.result_url }}" class="btn btn-sm btn-outline-success"><i class="bi bi-download"></i></a>
                            {% endif %}
                        </td>
                    </tr>
                    {% empty %}
                    <tr><td colspan="4" class="text-center py-4 text-muted">暂无任务</td></tr>
                    {% endfor %}
                </tbody>
            </table>
        </div>
    </div>
</div>
{% endblock %}
```

- [ ] **Step 6: Run tests to verify pass**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_spreadsheet_image_replace.py::TestSpreadsheetImageReplaceViews -q
```

Expected: PASS.

- [ ] **Step 7: Commit**

```powershell
git add src/apps/dashboard/views.py src/apps/dashboard/urls.py src/apps/dashboard/templates/dashboard/spreadsheet_image_replace.html tests/test_spreadsheet_image_replace.py
git commit -m "Add spreadsheet image replacement upload page"
```

---

### Task 6: Download View and Task Metadata Display

**Files:**
- Modify: `src/apps/dashboard/views.py`
- Modify: `src/apps/dashboard/urls.py`
- Modify: `src/apps/dashboard/templates/dashboard/background_task_detail.html`
- Test: `tests/test_spreadsheet_image_replace.py`

- [ ] **Step 1: Write failing download tests**

Append to `TestSpreadsheetImageReplaceViews`:

```python
    def test_download_returns_output_file_for_owner(self):
        from apps.dashboard.models import BackgroundTask

        output_path = Path('src/reports/spreadsheet_image_replace/test-output.xlsx')
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b'xlsx-data')
        self.addCleanup(lambda: output_path.exists() and output_path.unlink())

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
            status=BackgroundTask.STATUS_DONE,
            title='Done task',
            created_by=self.user,
            metadata={'output_path': str(output_path), 'output_filename': 'test-output.xlsx'},
        )

        response = self.client.get(f'/spreadsheet-image-replace/{task.id}/download/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get('Content-Type'), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.assertIn('test-output.xlsx', response.get('Content-Disposition'))

    def test_download_404_for_missing_or_unfinished_output(self):
        from apps.dashboard.models import BackgroundTask

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
            status=BackgroundTask.STATUS_PENDING,
            title='Pending task',
            created_by=self.user,
            metadata={},
        )

        response = self.client.get(f'/spreadsheet-image-replace/{task.id}/download/')

        self.assertEqual(response.status_code, 404)
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_spreadsheet_image_replace.py::TestSpreadsheetImageReplaceViews::test_download_returns_output_file_for_owner tests/test_spreadsheet_image_replace.py::TestSpreadsheetImageReplaceViews::test_download_404_for_missing_or_unfinished_output -q
```

Expected: FAIL with 404 for missing route.

- [ ] **Step 3: Add download view**

Add to `src/apps/dashboard/views.py`:

```python
@staff_required
@require_GET
def spreadsheet_image_replace_download(request, task_id):
    task = get_object_or_404(
        BackgroundTask.objects.filter(task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE),
        id=task_id,
    )
    if not _user_can_filter_accounts(request.user) and task.created_by_id != request.user.id:
        raise Http404('Not found')
    if task.status != BackgroundTask.STATUS_DONE:
        raise Http404('Output is not ready')
    metadata = task.metadata or {}
    output_path = Path(metadata.get('output_path') or '')
    if not output_path.exists() or not output_path.is_file():
        raise Http404('Output file not found')
    filename = metadata.get('output_filename') or output_path.name
    return FileResponse(
        output_path.open('rb'),
        as_attachment=True,
        filename=filename,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
```

- [ ] **Step 4: Add URL**

Modify `src/apps/dashboard/urls.py`:

```python
    path(
        'spreadsheet-image-replace/<int:task_id>/download/',
        views.spreadsheet_image_replace_download,
        name='spreadsheet_image_replace_download',
    ),
```

- [ ] **Step 5: Show metadata on task detail**

In `src/apps/dashboard/templates/dashboard/background_task_detail.html`, add rows inside the task info table:

```html
                {% if task.task_type == 'spreadsheet_image_replace' %}
                <tr><th>图片列</th><td>
                    {% for column in task.metadata.matched_columns %}
                        <span class="badge bg-light text-dark">{{ column.header }} ({{ column.url_count }})</span>
                    {% empty %}
                        -
                    {% endfor %}
                </td></tr>
                <tr><th>URL 单元格</th><td>{{ task.metadata.total_url_cells|default:"-" }}</td></tr>
                <tr><th>唯一图片</th><td>{{ task.metadata.unique_url_count|default:"-" }}</td></tr>
                <tr><th>替换数量</th><td>{{ task.metadata.replacement_count|default:"-" }}</td></tr>
                {% endif %}
```

- [ ] **Step 6: Run tests to verify pass**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_spreadsheet_image_replace.py::TestSpreadsheetImageReplaceViews -q
```

Expected: PASS.

- [ ] **Step 7: Commit**

```powershell
git add src/apps/dashboard/views.py src/apps/dashboard/urls.py src/apps/dashboard/templates/dashboard/background_task_detail.html tests/test_spreadsheet_image_replace.py
git commit -m "Add spreadsheet image replacement download"
```

---

### Task 7: Navigation and End-to-End Verification

**Files:**
- Modify: `src/apps/dashboard/templates/dashboard/base.html`
- Test: `tests/test_spreadsheet_image_replace.py`

- [ ] **Step 1: Write failing navigation test**

Append:

```python
    def test_sidebar_links_to_spreadsheet_image_replace(self):
        response = self.client.get('/products/')

        self.assertContains(response, '/spreadsheet-image-replace/')
        self.assertContains(response, '表格图片替换')
```

- [ ] **Step 2: Run test to verify failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_spreadsheet_image_replace.py::TestSpreadsheetImageReplaceViews::test_sidebar_links_to_spreadsheet_image_replace -q
```

Expected: FAIL because the sidebar link is not present.

- [ ] **Step 3: Add sidebar nav link**

Add this near the TikTok export links in `src/apps/dashboard/templates/dashboard/base.html`:

```html
        <a href="{% url 'spreadsheet_image_replace' %}" class="nav-link px-4 {% if 'spreadsheet_image_replace' in request.resolver_match.url_name %}active{% endif %}" style="font-size:13px">
            <i class="bi bi-file-earmark-spreadsheet"></i> <span>表格图片替换</span>
        </a>
```

- [ ] **Step 4: Run targeted tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_spreadsheet_image_replace.py tests/test_background_tasks.py::TestBackgroundTaskModel::test_background_task_percent_and_labels -q
```

Expected: PASS.

- [ ] **Step 5: Run migrations check**

Run:

```powershell
.\.venv\Scripts\python.exe src\manage.py makemigrations --check --dry-run
```

Expected: no model changes detected.

- [ ] **Step 6: Run broader regression tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_tiktok_export.py tests/test_background_tasks.py tests/test_spreadsheet_image_replace.py -q
```

Expected: PASS.

- [ ] **Step 7: Manual smoke test with the provided workbook**

Start the dev server if needed:

```powershell
.\.venv\Scripts\python.exe src\manage.py runserver 127.0.0.1:8000
```

Open `/spreadsheet-image-replace/`, upload:

```text
D:/xwechat_files/qq243664737_bcdc/msg/file/2026-07/lazada_tiktok_22323_1783080410_part1.xlsx
```

Expected:

- task detail shows matched columns including `main_image`, `property_1_image`, and `size_chart`
- unique URL progress advances rather than 59k cell progress
- completed task exposes a download link
- downloaded workbook keeps `Template`, `Instruction`, `Image`, `Example`, and hidden sheets
- repeated original URLs are replaced by identical new URLs

- [ ] **Step 8: Commit**

```powershell
git add src/apps/dashboard/templates/dashboard/base.html tests/test_spreadsheet_image_replace.py
git commit -m "Link spreadsheet image replacement page"
```
