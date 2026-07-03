import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from apps.storage.easyimage import EasyImageUploadResult
from openpyxl import Workbook
from openpyxl import load_workbook


def build_listing_workbook():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Template"

    headers = [
        "category",
        "brand",
        "product_name",
        "product_description",
        "main_image",
        "image_2",
        "property_1_image",
        "seller_sku",
        "size_chart",
        "product_property/100157",
    ]
    labels = [
        "Category",
        "Brand",
        "Product Name",
        "Product Description",
        "Main Product Image",
        "Product Image 2",
        "Primary variation image 1",
        "Seller SKU",
        "Size Chart",
        "Materials",
    ]

    for column_index, header in enumerate(headers, start=1):
        sheet.cell(row=1, column=column_index, value=header)
    for column_index, label in enumerate(labels, start=1):
        sheet.cell(row=3, column=column_index, value=label)

    sheet.cell(row=6, column=5, value="https://img.test/main-a.jpg")
    sheet.cell(row=7, column=5, value="https://img.test/main-a.jpg")
    sheet.cell(row=6, column=6, value="https://img.test/detail-a.jpg")
    sheet.cell(row=6, column=7, value="https://img.test/detail-a.jpg")
    sheet.cell(row=6, column=8, value="SKU-A")
    sheet.cell(row=7, column=8, value="SKU-B")
    sheet.cell(row=6, column=9, value="https://img.test/size-chart.jpg")
    sheet.cell(row=7, column=9, value="https://img.test/size-chart.jpg")

    hidden_attr_sheet = workbook.create_sheet("HiddenAttr")
    hidden_attr_sheet["A1"] = "must stay"

    return workbook


class TestSpreadsheetImageReplaceService(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmpdir.cleanup()

    def _write_temp_workbook(self, filename):
        path = Path(self.tmpdir.name) / filename
        build_listing_workbook().save(path)
        return path

    def test_scan_finds_known_image_columns_including_size_chart(self):
        from apps.export_app.spreadsheet_image_replace import scan_workbook_image_urls

        scan = scan_workbook_image_urls(build_listing_workbook())

        assert scan.total_url_cells == 6
        assert scan.unique_url_count == 3
        assert [column.header for column in scan.columns] == [
            "main_image",
            "image_2",
            "property_1_image",
            "size_chart",
        ]
        assert scan.url_counts["https://img.test/main-a.jpg"] == 2
        assert scan.url_counts["https://img.test/detail-a.jpg"] == 2
        assert scan.url_counts["https://img.test/size-chart.jpg"] == 2

    def test_scan_requires_template_sheet(self):
        from apps.export_app.spreadsheet_image_replace import scan_workbook_image_urls

        workbook = Workbook()
        workbook.active.title = "NotTemplate"

        with pytest.raises(ValueError, match="Template sheet not found"):
            scan_workbook_image_urls(workbook)

    def test_replace_image_urls_reuses_one_new_url_for_duplicates(self):
        from apps.export_app.spreadsheet_image_replace import (
            replace_workbook_image_urls,
            scan_workbook_image_urls,
        )

        workbook = build_listing_workbook()
        scan = scan_workbook_image_urls(workbook)
        mapping = {
            "https://img.test/main-a.jpg": "https://cdn.test/new-main.jpg",
            "https://img.test/detail-a.jpg": "https://cdn.test/new-detail.jpg",
            "https://img.test/size-chart.jpg": "https://cdn.test/new-size.jpg",
        }

        replaced = replace_workbook_image_urls(workbook, scan, mapping)

        sheet = workbook["Template"]
        assert replaced == 6
        assert sheet["E6"].value == "https://cdn.test/new-main.jpg"
        assert sheet["E7"].value == "https://cdn.test/new-main.jpg"
        assert sheet["F6"].value == "https://cdn.test/new-detail.jpg"
        assert sheet["G6"].value == "https://cdn.test/new-detail.jpg"
        assert sheet["I6"].value == "https://cdn.test/new-size.jpg"
        assert sheet["I7"].value == "https://cdn.test/new-size.jpg"
        assert sheet["H6"].value == "SKU-A"
        assert workbook["HiddenAttr"]["A1"].value == "must stay"

    def test_replace_image_urls_matches_stripped_scan_values(self):
        from apps.export_app.spreadsheet_image_replace import (
            replace_workbook_image_urls,
            scan_workbook_image_urls,
        )

        workbook = build_listing_workbook()
        sheet = workbook["Template"]
        sheet["E6"] = "  https://img.test/main-a.jpg  "
        scan = scan_workbook_image_urls(workbook)

        replaced = replace_workbook_image_urls(
            workbook,
            scan,
            {"https://img.test/main-a.jpg": "https://cdn.test/new-main.jpg"},
        )

        assert replaced == 2
        assert sheet["E6"].value == "https://cdn.test/new-main.jpg"
        assert sheet["E7"].value == "https://cdn.test/new-main.jpg"

    def test_save_workbook_bytes_preserves_other_sheets(self):
        from apps.export_app.spreadsheet_image_replace import save_workbook_bytes

        workbook = build_listing_workbook()

        data = save_workbook_bytes(workbook)

        reloaded = load_workbook(io.BytesIO(data), data_only=False)
        assert "HiddenAttr" in reloaded.sheetnames
        assert reloaded["HiddenAttr"]["A1"].value == "must stay"

    def test_process_workbook_uploads_each_unique_url_once_and_writes_output(self):
        from apps.export_app.spreadsheet_image_replace import process_spreadsheet_image_replace

        input_path = self._write_temp_workbook("input.xlsx")
        output_dir = Path(self.tmpdir.name) / "out"
        downloads = []
        uploads = []

        def fake_download(url):
            downloads.append(url)
            return b"original-image-bytes"

        def fake_reencode(data, nonce):
            return {
                "data": b"new-image-bytes-" + nonce.encode("ascii"),
                "content_type": "image/jpeg",
                "extension": "jpg",
                "sha256": nonce,
            }

        def fake_upload(data, filename, content_type):
            uploads.append((data, filename, content_type))
            return EasyImageUploadResult(
                url=f"https://cdn.test/{filename}",
                delete_url=f"https://cdn.test/delete/{filename}",
            )

        with (
            patch("apps.export_app.spreadsheet_image_replace._download_image_bytes", side_effect=fake_download),
            patch("apps.export_app.spreadsheet_image_replace.reencode_image_variant", side_effect=fake_reencode),
            patch("apps.export_app.spreadsheet_image_replace.upload_image_bytes", side_effect=fake_upload),
        ):
            result = process_spreadsheet_image_replace(
                input_path=input_path,
                output_dir=output_dir,
                original_filename="sample.xlsx",
            )

        assert len(downloads) == 3
        assert len(uploads) == 3
        assert result.unique_url_count == 3
        assert result.total_url_cells == 6
        assert result.replacement_count == 6
        assert result.output_path.exists()

        workbook = load_workbook(result.output_path)
        sheet = workbook["Template"]
        assert sheet["E6"].value.startswith("https://cdn.test/")
        assert sheet["E6"].value == sheet["E7"].value
        assert sheet["I6"].value == sheet["I7"].value

    def test_process_workbook_reports_failing_url(self):
        from apps.export_app.spreadsheet_image_replace import (
            SpreadsheetImageReplaceError,
            process_spreadsheet_image_replace,
        )

        input_path = self._write_temp_workbook("input.xlsx")

        with patch(
            "apps.export_app.spreadsheet_image_replace._download_image_bytes",
            side_effect=RuntimeError("download failed"),
        ):
            with pytest.raises(SpreadsheetImageReplaceError) as exc_info:
                process_spreadsheet_image_replace(input_path=input_path)

        assert "https://img.test/" in exc_info.value.url
        assert "download failed" in str(exc_info.value)


class TestSpreadsheetImageReplaceTask(TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.input_path = Path(self.tmpdir.name) / "input.xlsx"
        build_listing_workbook().save(self.input_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_task_marks_background_task_done_with_download_url(self):
        from apps.dashboard.models import BackgroundTask
        from apps.dashboard.tasks import run_spreadsheet_image_replace_task

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
            title="Replace images",
            total=3,
            metadata={
                "input_path": str(self.input_path),
                "original_filename": "input.xlsx",
            },
        )
        output_path = Path(self.tmpdir.name) / "output.xlsx"
        output_path.write_bytes(b"xlsx")
        fake_result = SimpleNamespace(
            output_path=output_path,
            output_filename="output.xlsx",
            total_url_cells=6,
            unique_url_count=3,
            replacement_count=6,
            columns=[{"header": "main_image", "url_count": 2}],
            replacements={
                "https://img.test/main-a.jpg": "https://cdn.test/new-main.jpg",
            },
        )

        with patch("apps.dashboard.tasks.process_spreadsheet_image_replace", return_value=fake_result):
            returned = run_spreadsheet_image_replace_task.run(task.id)

        task.refresh_from_db()
        self.assertEqual(returned, task.id)
        self.assertEqual(task.status, BackgroundTask.STATUS_DONE)
        self.assertEqual(task.completed, 3)
        self.assertEqual(task.result_url, f"/spreadsheet-image-replace/{task.id}/download/")
        self.assertEqual(task.metadata["output_path"], str(output_path))
        self.assertEqual(task.metadata["replacement_count"], 6)

    def test_task_does_not_write_success_results_after_terminal_status(self):
        from apps.dashboard.models import BackgroundTask
        from apps.dashboard.tasks import run_spreadsheet_image_replace_task

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
            title="Replace images",
            total=3,
            metadata={
                "input_path": str(self.input_path),
                "original_filename": "input.xlsx",
            },
        )
        output_path = Path(self.tmpdir.name) / "output.xlsx"
        output_path.write_bytes(b"xlsx")
        fake_result = SimpleNamespace(
            output_path=output_path,
            output_filename="output.xlsx",
            total_url_cells=6,
            unique_url_count=3,
            replacement_count=6,
            columns=[{"header": "main_image", "url_count": 2}],
            replacements={
                "https://img.test/main-a.jpg": "https://cdn.test/new-main.jpg",
            },
        )

        def stop_task_then_return(*args, **kwargs):
            BackgroundTask.objects.filter(id=task.id).update(status=BackgroundTask.STATUS_STOPPED)
            return fake_result

        with patch("apps.dashboard.tasks.process_spreadsheet_image_replace", side_effect=stop_task_then_return):
            returned = run_spreadsheet_image_replace_task.run(task.id)

        task.refresh_from_db()
        self.assertEqual(returned, task.id)
        self.assertEqual(task.status, BackgroundTask.STATUS_STOPPED)
        self.assertEqual(task.completed, 0)
        self.assertEqual(task.result_url, "")
        self.assertNotIn("output_path", task.metadata)
        self.assertNotIn("replacement_count", task.metadata)

    def test_task_marks_background_task_failed(self):
        from apps.dashboard.models import BackgroundTask
        from apps.dashboard.tasks import run_spreadsheet_image_replace_task

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
            title="Replace images",
            total=3,
            metadata={
                "input_path": str(self.input_path),
                "original_filename": "input.xlsx",
            },
        )

        with patch("apps.dashboard.tasks.process_spreadsheet_image_replace", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                run_spreadsheet_image_replace_task.run(task.id)

        task.refresh_from_db()
        self.assertEqual(task.status, BackgroundTask.STATUS_FAILED)
        self.assertIn("boom", task.error_message)


class TestSpreadsheetImageReplaceViews(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="password",
        )
        self.user.profile.role = "admin"
        self.user.profile.save()
        self.user.refresh_from_db()
        self.client.force_login(self.user)

    def _xlsx_upload(self):
        buffer = io.BytesIO()
        build_listing_workbook().save(buffer)
        buffer.seek(0)
        buffer.name = "input.xlsx"
        return buffer

    def test_upload_page_renders(self):
        response = self.client.get("/spreadsheet-image-replace/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "表格图片替换")
        self.assertContains(response, "xlsx")

    def test_post_upload_creates_background_task_and_dispatches(self):
        from apps.dashboard.models import BackgroundTask

        with patch("apps.dashboard.tasks.run_spreadsheet_image_replace_task") as mocked_task:
            mocked_task.delay.return_value.id = "celery-123"

            response = self.client.post(
                "/spreadsheet-image-replace/",
                {"file": self._xlsx_upload()},
            )

        self.assertEqual(response.status_code, 302)
        task = BackgroundTask.objects.get(task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE)
        self.assertEqual(response["Location"], f"/tasks/{task.id}/")
        self.assertTrue(Path(task.metadata["input_path"]).exists())
        self.assertEqual(task.metadata["original_filename"], "input.xlsx")
        mocked_task.delay.assert_called_once_with(task.id)

    def test_post_upload_rejects_non_xlsx(self):
        from apps.dashboard.models import BackgroundTask

        upload = SimpleUploadedFile("bad.txt", b"not xlsx", content_type="text/plain")

        response = self.client.post("/spreadsheet-image-replace/", {"file": upload})

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            BackgroundTask.objects.filter(
                task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE
            ).exists()
        )

    def test_download_returns_output_file_for_owner(self):
        from apps.dashboard.models import BackgroundTask

        output_path = Path("src/reports/spreadsheet_image_replace/test-output.xlsx")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"xlsx-data")
        self.addCleanup(lambda: output_path.unlink(missing_ok=True))
        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
            status=BackgroundTask.STATUS_DONE,
            title="Done task",
            created_by=self.user,
            metadata={
                "output_path": str(output_path),
                "output_filename": "test-output.xlsx",
            },
        )

        response = self.client.get(f"/spreadsheet-image-replace/{task.id}/download/")
        self.addCleanup(response.close)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertIn("test-output.xlsx", response["Content-Disposition"])

    def test_download_404_for_missing_or_unfinished_output(self):
        from apps.dashboard.models import BackgroundTask

        task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_SPREADSHEET_IMAGE_REPLACE,
            status=BackgroundTask.STATUS_PENDING,
            title="Pending task",
            created_by=self.user,
            metadata={},
        )

        response = self.client.get(f"/spreadsheet-image-replace/{task.id}/download/")

        self.assertEqual(response.status_code, 404)

    def test_sidebar_links_to_spreadsheet_image_replace(self):
        response = self.client.get("/products/")

        self.assertContains(response, "/spreadsheet-image-replace/")
        self.assertContains(response, "表格图片替换")
