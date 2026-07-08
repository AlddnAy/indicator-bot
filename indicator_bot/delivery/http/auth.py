"""
Panel kimlik doğrulama (authentication) yardımcıları.

İçerik:
    - login_required: korumalı endpoint'ler için decorator (session'da user yoksa
      tarayıcıyı /login'e yönlendirir, API isteğini 401 JSON ile reddeder).
    - validate_username / validate_password: yeni kullanıcı doğrulama kuralları.
    - seed_initial_users: DB boşsa başlangıç kullanıcılarını hash'leyerek ekler.

GÜVENLİK:
    - Şifreler yalnızca werkzeug pbkdf2:sha256 hash'i olarak saklanır; düz metin
      hiçbir yerde loglanmaz/dönmez.
    - login_required session["user"] varlığına bakar; session çerezi app.secret_key
      ile imzalıdır (kurcalanamaz).
"""

from __future__ import annotations

import logging
import re
from functools import wraps

from flask import jsonify, redirect, request, session
from werkzeug.security import generate_password_hash

logger = logging.getLogger(__name__)

# Kullanıcı adı kuralı: 3+ karakter, yalnızca harf/rakam, nokta ve alt çizgi.
_USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{3,}$")

# Şifre minimum uzunluğu.
_MIN_PASSWORD_LEN = 6


# ─────────────────────────────────────────────────────────────────────────────
# Doğrulama yardımcıları
# ─────────────────────────────────────────────────────────────────────────────
def validate_username(username: str) -> str | None:
    """
    Kullanıcı adını doğrula. Geçerliyse None, değilse hata mesajı (str) döner.

    Kural: en az 3 karakter; sadece harf, rakam, nokta ve alt çizgi.
    """
    if not username or not username.strip():
        return "kullanıcı adı boş olamaz"
    if not _USERNAME_RE.match(username):
        return "kullanıcı adı en az 3 karakter olmalı ve yalnızca harf, rakam, nokta, alt çizgi içermeli"
    return None


def validate_password(password: str) -> str | None:
    """Şifreyi doğrula. Geçerliyse None, değilse hata mesajı döner. Kural: 6+ karakter."""
    if not password or len(password) < _MIN_PASSWORD_LEN:
        return f"şifre en az {_MIN_PASSWORD_LEN} karakter olmalı"
    return None


# ─────────────────────────────────────────────────────────────────────────────
# login_required decorator
# ─────────────────────────────────────────────────────────────────────────────
def _wants_json() -> bool:
    """
    İsteğin JSON yanıt beklediğini (yani tarayıcı sayfası değil API çağrısı
    olduğunu) sezinle. Böylece API'de redirect yerine 401 JSON döneriz.

    Kriter: yol /api ile başlıyor, ya da Accept header'ı JSON istiyor.
    """
    if request.path.startswith("/api"):
        return True
    accept = request.headers.get("Accept", "")
    # Tarayıcı gezinme istekleri genelde text/html ister; fetch çağrıları JSON.
    if "application/json" in accept and "text/html" not in accept:
        return True
    return False


def login_required(view):
    """
    Korumalı endpoint decorator'ı.

    Session'da "user" yoksa:
        - API/JSON isteği ise → 401 {"ok": false, "error": "giriş gerekli"}
        - Tarayıcı isteği ise → /login'e redirect (panel görünmeden).
    """
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not session.get("user"):
            if _wants_json():
                return jsonify({"ok": False, "error": "giriş gerekli"}), 401
            return redirect("/login")
        return view(*args, **kwargs)

    return wrapper


# ─────────────────────────────────────────────────────────────────────────────
# Başlangıç kullanıcıları (seed)
# ─────────────────────────────────────────────────────────────────────────────
# Sadece tablo BOŞken eklenecek başlangıç hesapları. Şifreler burada düz metin
# görünse de yalnızca ilk kurulum içindir ve DB'ye HASH'li yazılır.
_INITIAL_USERS = [
    ("AlddnAy", "Kepler10B*"),
    ("d.luffy91", "sifreniunutma123!"),
]


def seed_initial_users(user_repo) -> None:
    """
    users tablosu boşsa (count()==0) başlangıç kullanıcılarını ekle.

    Şifreler generate_password_hash (pbkdf2:sha256) ile hash'lenir; created_by="system".
    Tablo doluysa hiçbir şey yapmaz (tekrar eklemez) — idempotent.
    """
    if user_repo.count() != 0:
        return  # Zaten kullanıcı var; seed atlanır.

    for username, plain in _INITIAL_USERS:
        pw_hash = generate_password_hash(plain, method="pbkdf2:sha256")
        user_repo.create_user(username, pw_hash, created_by="system")
    logger.info("Başlangıç kullanıcıları eklendi (%s adet).", len(_INITIAL_USERS))
