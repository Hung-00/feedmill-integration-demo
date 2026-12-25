class MappingError(ValueError):
    """Dữ liệu sai cấu trúc/nghiệp vụ – thử lại vô ích → đưa thẳng vào DLQ."""


class RetryableError(RuntimeError):
    """Lỗi tạm thời (hệ thống đích down, dữ liệu phụ thuộc chưa tới) → retry có trễ."""


class SoapFaultError(RuntimeError):
    """Hệ thống SOAP trả về Fault. faultcode Client = request sai → retry vô ích."""

    def __init__(self, code: str, message: str):
        super().__init__(f"SOAP Fault {code}: {message}")
        self.code = code
        self.message = message

    @property
    def is_client_fault(self) -> bool:
        return self.code.rsplit(":", 1)[-1] == "Client"
