"""后台账号登录。令牌放在请求头里，不写进页面日志。"""
from __future__ import annotations

import hashlib
import hmac
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.user import User


def hash_password(password: str) -> str:
    salt = get_settings().secret_key.encode()
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 120_000)
    return digest.hex()


def verify_password(password: str, password_hash: str) -> bool:
    return hmac.compare_digest(hash_password(password), password_hash)


DEFAULT_MEMBER_PASSWORD = "Szdjcj84654"
MEMBER_SEEDS = (("caiwu", "财务"), ("yunying", "运营"))


def ensure_user_sections() -> None:
    """老库补上可见板块。空着表示还没单独授权，按默认的店铺相关。"""
    from sqlalchemy import inspect, text

    from app.db.session import engine

    try:
        names = {col["name"] for col in inspect(engine).get_columns("sys_user")}
    except Exception:
        return
    if "section_keys" in names:
        return
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE sys_user ADD COLUMN section_keys VARCHAR(64) NULL"))


def ensure_admin(db: Session) -> None:
    settings = get_settings()
    username = settings.init_admin_username.strip() or "admin"
    existing = db.scalar(select(User).where(User.username == username))
    if existing is not None:
        return
    db.add(
        User(
            username=username,
            password_hash=hash_password(settings.init_admin_password),
            display_name=username,
        )
    )
    db.commit()


def ensure_members(db: Session) -> None:
    """补上财务和运营。已有的账号不改密码、不改已保存的板块。"""
    password_hash = hash_password(DEFAULT_MEMBER_PASSWORD)
    added = False
    for username, display_name in MEMBER_SEEDS:
        existing = db.scalar(select(User).where(User.username == username))
        if existing is not None:
            continue
        db.add(User(username=username, password_hash=password_hash, display_name=display_name))
        added = True
    if added:
        db.commit()


def authenticate(db: Session, username: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.username == username.strip()))
    if user is None or not verify_password(password, user.password_hash):
        return None
    return user


def password_tag(password_hash: str) -> str:
    """密码指纹：12 位，嵌在令牌签名末尾，改密码后旧令牌立即失效。"""
    return hashlib.sha256(password_hash.encode()).hexdigest()[:12]


# 签名固定 64 位：前 52 位是真正的签名，后 12 位是密码指纹。
# 这样令牌仍是 4 段、签名仍是 64 位 hex，浏览器插件不用改。
_SIGN_LEN = 52
_TAG_LEN = 12


def _sign(payload: str, pwd_tag: str, secret_key: str) -> str:
    digest = hmac.new(secret_key.encode(), f"{payload}|{pwd_tag}".encode(), hashlib.sha256).hexdigest()
    return digest[:_SIGN_LEN] + pwd_tag


def issue_token(user: User) -> str:
    settings = get_settings()
    expires = int(time.time()) + settings.token_expire_minutes * 60
    payload = f"{user.id}|{user.username}|{expires}"
    signature = _sign(payload, password_tag(user.password_hash), settings.secret_key)
    return f"{payload}|{signature}"


def read_token(token: str) -> tuple[int, str, str] | None:
    parts = token.split("|")
    if len(parts) != 4:
        return None
    user_id, username, expires, signature = parts
    if len(signature) != _SIGN_LEN + _TAG_LEN:
        return None
    pwd_tag = signature[_SIGN_LEN:]
    payload = f"{user_id}|{username}|{expires}"
    expected = _sign(payload, pwd_tag, get_settings().secret_key)
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        if int(expires) < int(time.time()):
            return None
        return int(user_id), username, pwd_tag
    except ValueError:
        return None
