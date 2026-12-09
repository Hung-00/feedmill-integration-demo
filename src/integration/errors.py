class MappingError(ValueError):
    """Dữ liệu sai cấu trúc/nghiệp vụ – thử lại vô ích → đưa thẳng vào DLQ."""


class RetryableError(RuntimeError):
    """Lỗi tạm thời (hệ thống đích down, dữ liệu phụ thuộc chưa tới) → retry có trễ."""
