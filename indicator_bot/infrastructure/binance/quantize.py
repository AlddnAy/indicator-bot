"""
Binance LOT_SIZE / PRICE_FILTER için sayı yuvarlama yardımcıları.

Binance, miktar ve fiyat alanlarının borsa tarafından belirlenen 'adım büyüklüğü'ne
(stepSize, tickSize) bölünebilir olmasını ister. Aksi halde -1013 / "Quantity has
too much precision" / "Invalid price" gibi hatalar döner.

Burada:
    - Yuvarlama YÖNÜ her zaman AŞAĞI (floor) — bakiye veya borsa limitleri yukarı
      yuvarlanırsa kabul olmaz; aşağı yuvarlandığında en kötü ihtimal birkaç satoshi
      kaybedilir.
    - Float kesinliği yerine Decimal kullanılır; 0.1+0.2 gibi binary kayma
      problemlerinden kaçınmak için.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, Decimal, InvalidOperation


def quantize_down_to_step(value: float, step: float) -> float:
    """
    'value'yu 'step'in tam katına aşağı yuvarla.

    Örnek:
        quantize_down_to_step(0.123456789, 0.001) → 0.123
        quantize_down_to_step(42.7, 0.5)          → 42.5
        quantize_down_to_step(0.99, 1.0)          → 0.0

    step <= 0 veya geçersizse value olduğu gibi döner — koruma amaçlı.
    """
    # Negatif / sıfır step'i destekleme; broker'ın işine yarayacak bir şey değil.
    if step is None or step <= 0:
        return float(value)

    try:
        # str() üzerinden Decimal'a geçmek float'ın binary kaymasını engeller.
        v = Decimal(str(value))
        s = Decimal(str(step))
    except (InvalidOperation, ValueError):
        # Bir nedenle parse edilemezse orjinali döndür (executor zaten gönderse de borsa reddedecektir).
        return float(value)

    # Asıl yuvarlama: (v / s) tamsayıya floor + tekrar s ile çarp.
    # ROUND_DOWN = pozitif yöne doğru sıfıra kırpma (negatif değer beklenmiyor).
    quantized = (v / s).quantize(Decimal("1"), rounding=ROUND_DOWN) * s
    return float(quantized)


def decimals_for_step(step: float) -> int:
    """
    Bir 'step' değerinin kaç ondalık basamağa sahip olduğunu döndürür —
    raporlama / log formatlamada işe yarar (Binance'e gönderim için zaten
    quantize_down_to_step yetiyor).

    Örnek:
        decimals_for_step(0.001) → 3
        decimals_for_step(1.0)   → 0
        decimals_for_step(0.5)   → 1
    """
    if step is None or step <= 0:
        return 8  # bilinmiyorsa cömert davran
    s = Decimal(str(step)).normalize()
    # exponent negatif ise basamak sayısı = -exp; pozitif veya 0 ise 0.
    exp = s.as_tuple().exponent
    return max(0, -int(exp))
