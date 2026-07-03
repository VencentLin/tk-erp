# Spreadsheet Image Dedup Replacement Design

## Goal

Add an ERP page that accepts a TikTok/Lazada listing workbook, replaces every image URL in the listing sheet with a newly uploaded image variant, and returns a new workbook with all non-image content preserved.

The sample workbook is `lazada_tiktok_22323_1783080410_part1.xlsx`. Its `Template` sheet has 7,642 rows and 38 columns. Image URL columns found in the sample are:

- `main_image`
- `image_2` through `image_9`
- `property_1_image`
- `size_chart`

The same original URL can appear many times. The system must generate one new image per unique original URL, then replace every matching cell with that same new URL.

## User Flow

1. User opens a new dashboard page under the TikTok/export area.
2. User uploads an `.xlsx` workbook.
3. The page creates a background task and redirects to the task detail or task list.
4. The task scans the workbook, processes unique image URLs, writes a replacement workbook, and exposes a download link when done.

## Workbook Scanning

The first implementation targets the `Template` sheet because that is where TikTok/Lazada listing rows live.

The task identifies image URL cells using both header-based and value-based rules:

- Always include known image fields: `main_image`, `image_2` to `image_9`, `property_1_image`, and `size_chart`.
- Also inspect every column in `Template`; if data rows contain HTTP or HTTPS URL values and the header or display label looks image-related, include the column and record it in task metadata.
- Store the matched column headers and URL counts in task metadata so missed or unexpected columns are visible during review.

The task only edits cells whose value is a plain HTTP or HTTPS URL. Other cells, formulas, formatting, hidden sheets, validation data, and workbook structure are preserved by loading and saving with `openpyxl`.

## Image Processing

Image processing reuses the existing TikTok image variant behavior:

- Download the original image URL.
- Re-encode the image with a random nonce in metadata/comment data so the file hash changes.
- Preserve PNG output for images with alpha or PNG source format.
- Use JPEG output for normal RGB images.
- Upload through the existing `upload_image_bytes` function, so the active storage backend decides whether images go to EasyImage or local static storage.

The replacement map is one-to-one:

`original_url -> uploaded_variant_url`

All occurrences of `original_url` in scanned image columns are replaced with the same `uploaded_variant_url`.

## Background Task

Add a new background task type, for example `spreadsheet_image_replace`.

Task metadata should include:

- input filename
- output filename
- matched image columns
- total image URL cells
- unique URL count
- replacement count
- failed URL if the task fails

Progress total is the unique URL count. Each successful unique URL increments completed progress. If an image download or upload fails, the task fails and records the failing URL and error message.

The first version fails fast instead of producing a partial workbook. This avoids silently leaving some original URLs in an upload-ready file.

## UI

Add a compact dashboard page with:

- file upload for `.xlsx`
- short status copy explaining that duplicate URLs are processed once
- submit button
- optional recent task table filtered to this task type

The download entry can be the existing background task detail/list result link. The page should fit the existing Bootstrap dashboard style and not introduce a new design system.

## Testing

Tests should cover:

- duplicate URL cells trigger one download/upload and all occurrences are replaced
- `size_chart` is included
- `property_1_image` is included
- non-image fields and unrelated sheets are preserved
- task metadata records matched columns and counts
- image download/upload failure marks the background task failed and does not expose a partial result

## Out Of Scope

- CSV or XLS support
- partial-success workbooks
- manual column selection
- deleting uploaded replacement images after workbook download
