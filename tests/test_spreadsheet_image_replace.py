import pytest
from openpyxl import Workbook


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


class TestSpreadsheetImageReplaceService:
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
