"""开发自造的模拟文书（V7 10.1）：覆盖 12 类文书、植入已知缺陷、配套模板与答案卡。"""

from chartproof.simdocs.docs import (
    DEFAULT_IDENTITY,
    DEFECT_EXPECTED_ISSUES,
    DEFECT_OVERRIDES,
    DOC_CODES,
    DOC_NAMES,
    STANDARD_VALUES,
    BuiltDoc,
    build_document,
    generate_samples,
    render_image_pdf,
    render_pdf,
    render_photo,
    template_from_pages,
    write_preset_templates,
)

__all__ = [
    "DEFECT_EXPECTED_ISSUES",
    "DEFECT_OVERRIDES",
    "DEFAULT_IDENTITY",
    "DOC_CODES",
    "DOC_NAMES",
    "STANDARD_VALUES",
    "BuiltDoc",
    "build_document",
    "generate_samples",
    "render_image_pdf",
    "render_pdf",
    "render_photo",
    "template_from_pages",
    "write_preset_templates",
]
