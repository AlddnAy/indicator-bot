"""
Domain seviyesinde anlamlı hata tipleri.

HTTP status kodu burada tutulmaz; delivery katmanı bu hataları uygun koda çevirir.
"""


class DomainValidationError(ValueError):
    """
    Webhook gövdesi iş kurallarına uymuyor (eksik alan, yanlış tip, vb.).

    Örnek: islem "LONG" değil, hacim <= 0.
    """

    pass
