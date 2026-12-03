ALTER TABLE resume_source_span DROP CONSTRAINT IF EXISTS resume_source_span_extraction_method_check;
ALTER TABLE resume_source_span ADD CONSTRAINT resume_source_span_extraction_method_check CHECK (
    extraction_method IN ('pdf_text', 'ocr', 'docx_paragraph', 'docx_table', 'docx_header', 'docx_footer', 'layout_detection', 'manual')
);
