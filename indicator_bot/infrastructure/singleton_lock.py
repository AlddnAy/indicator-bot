"""
Process'ler arası singleton kilidi — gunicorn vb. ile birden fazla worker
açıldığında yalnızca bir worker'ın arka plan görevini (Telegram poller,
position summary döngüsü) başlatmasını sağlar.

Neden gerekli?
    Telegram getUpdates: aynı bot token'ı için iki paralel sorgu → 409 Conflict.
    Position summary döngüsü: her worker kendi periyoduyla Telegram'a duplike mesaj.

Yaklaşım:
    /tmp altında (veya $TMPDIR) bir lock dosyası aç + üzerinde non-blocking
    fcntl.LOCK_EX | LOCK_NB iste. Alabilen worker singleton sayılır; alamayan
    sessizce çekilir.

    Dosya tanıtıcısı (file descriptor) süreç ömrü boyunca açık tutulur — kapanırsa
    kilit serbest kalır ve başka bir worker alır (graceful restart vb. için ideal).

POSIX'e özel: fcntl modülü Windows'ta yok. Windows'ta her zaman True döner;
bu durumda kullanıcı tek worker ile çalıştırmalı (geliştirme zaten genelde tek
process — gunicorn Linux'ta).
"""

from __future__ import annotations

import logging
import os
import tempfile
from typing import IO

logger = logging.getLogger(__name__)

# Kilit dosya tanıtıcılarını modül seviyesinde tut → garbage collection
# kilidi serbest bırakmasın. Worker process'i bitince OS otomatik temizler.
_LOCK_HANDLES: dict[str, IO[bytes]] = {}


def acquire_singleton(name: str) -> bool:
    """
    `name` ile tanımlı kaynak için non-blocking kilit dene.

    Args:
        name: Kaynağın insan-okunabilir adı (ör. "telegram-poller").
              Dosya adında kullanılacak — yalın karakterler tercih et.

    Returns:
        True  → kilit alındı (bu worker singleton).
        False → başka bir worker zaten tutuyor (sessizce çekil).

    Davranış:
        - POSIX (mac/Linux): fcntl.LOCK_EX | LOCK_NB ile non-blocking deneme.
        - Windows: fcntl yok → her zaman True (kullanıcı tek worker kullanmalı).
        - Hata durumunda True döner (lock mekanizması bozuk olsa bile,
          eski davranışa — singleton garantisi yok — düş).
    """
    try:
        import fcntl  # POSIX-only; Windows'ta ImportError.
    except ImportError:
        # Windows: kilit yok, geçişe izin ver. README'de uyarı var.
        logger.debug("fcntl yok (Windows?); singleton kilidi atlandı: %s", name)
        return True

    # Tekrar çağrılırsa aynı handle'ı koru — yeniden kilit denemeye gerek yok.
    if name in _LOCK_HANDLES:
        return True

    # Lock dosyası: $TMPDIR (mac) veya /tmp altında.
    # name'i dosya adına güvenli hale getir.
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)
    lock_path = os.path.join(tempfile.gettempdir(), f"indicator-bot.{safe}.lock")

    try:
        fh = open(lock_path, "a+b")
    except OSError as exc:
        # Dosya açılamıyorsa (izin vb.) geri uyumlu davran: True dön.
        logger.warning("Singleton kilit dosyası açılamadı %s: %s", lock_path, exc)
        return True

    try:
        # Non-blocking exclusive lock. Tutamazsak BlockingIOError fırlatır.
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        # Başka worker tutuyor; dosyayı kapat (handle'ı tutmaya gerek yok).
        fh.close()
        logger.info(
            "Singleton kilidi başka worker'da: %s — bu worker'da arka plan görevi başlamayacak.",
            name,
        )
        return False
    except OSError as exc:
        # Beklenmedik POSIX hatası — geri uyumlu davran.
        fh.close()
        logger.warning("Singleton flock hata %s: %s", name, exc)
        return True

    # Process boyunca handle açık kalmalı; modül-global dict'te tut.
    # PID'i dosyaya yaz — debug için (zorunlu değil).
    try:
        fh.seek(0)
        fh.truncate(0)
        fh.write(f"{os.getpid()}\n".encode("utf-8"))
        fh.flush()
    except OSError:
        # Yazma başarısız olsa bile kilit alındı; sessiz geç.
        pass

    _LOCK_HANDLES[name] = fh
    logger.info("Singleton kilidi alındı: %s (pid=%s)", name, os.getpid())
    return True
