"""注册与账号密码重置。图片验证码只用于限制自动尝试。"""
from __future__ import annotations

import base64
import io
import secrets
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import models
from ..crypto import dedupe_digest, decrypt_json, encrypt_json
from ..db import utcnow
from ..deps import get_db
from ..errors import ApiError
from ..security import hash_password

router = APIRouter(prefix="/api/auth", tags=["account-access"])


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_]+$")
    phone: str = Field(pattern=r"^1[3-9][0-9]{9}$")
    password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)
    captcha_id: str = Field(min_length=32, max_length=64)
    captcha: str = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def passwords_match(self):
        if self.password != self.confirm_password:
            raise ValueError("两次输入的密码不一致")
        if not any(c.isalpha() for c in self.password) or not any(c.isdigit() for c in self.password):
            raise ValueError("密码须同时包含字母和数字")
        return self


def identity_user(db: Session, username: str, key: str):
    identity = db.scalar(select(models.UserIdentity).where(
        models.UserIdentity.username_digest == dedupe_digest(key, "username", username)
    ))
    return db.get(models.User, identity.user_id) if identity else None


def display_username(db: Session, user: models.User, key: str) -> str:
    identity = db.get(models.UserIdentity, user.id)
    return decrypt_json(key, identity.encrypted_identity)["username"] if identity else user.username


def throttle(db: Session, key: str, scope: str, value: str, maximum: int) -> None:
    now = utcnow()
    ident = dedupe_digest(key, "auth-limit", scope, value)
    row = db.get(models.AuthAttempt, ident)
    if row is None:
        try:
            with db.begin_nested():
                db.add(models.AuthAttempt(id=ident, window_start=now, count=0))
                db.flush()
        except IntegrityError:
            pass
    db.execute(update(models.AuthAttempt).where(
        models.AuthAttempt.id == ident,
        models.AuthAttempt.window_start <= now - timedelta(minutes=15),
    ).values(window_start=now, count=0).execution_options(synchronize_session=False))
    accepted = db.execute(update(models.AuthAttempt).where(
        models.AuthAttempt.id == ident, models.AuthAttempt.count < maximum,
    ).values(count=models.AuthAttempt.count + 1)).rowcount
    db.commit()
    if not accepted:
        raise ApiError("AUTH_RATE_LIMIT", 429, "尝试过于频繁，请 15 分钟后再试")


def captcha_image(answer: str) -> str:
    canvas = Image.new("RGB", (210, 72), "#eef4fb")
    draw = ImageDraw.Draw(canvas)
    fonts = (r"C:\Windows\Fonts\arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
    font = next((ImageFont.truetype(p, 36) for p in fonts if Path(p).is_file()), ImageFont.load_default(size=36))
    for _ in range(9):
        draw.line((secrets.randbelow(210), secrets.randbelow(72), secrets.randbelow(210), secrets.randbelow(72)),
                  fill="#b4c7dd", width=1)
    for i, char in enumerate(answer):
        draw.text((12 + i * 38, 12 + secrets.randbelow(10)), char, font=font, fill="#25436c")
    data = io.BytesIO()
    canvas.save(data, format="PNG")
    return "data:image/png;base64," + base64.b64encode(data.getvalue()).decode()


@router.get("/captcha")
def get_captcha(request: Request, response: Response, purpose: Literal["register", "reset"],
                db: Session = Depends(get_db)) -> dict:
    key = request.app.state.settings.data_encryption_key
    throttle(db, key, "captcha-ip", request.client.host if request.client else "unknown", 60)
    now = utcnow()
    db.execute(delete(models.AuthCaptcha).where(models.AuthCaptcha.expires_at < now))
    db.execute(delete(models.AuthAttempt).where(models.AuthAttempt.window_start < now - timedelta(days=1)))
    ident = uuid.uuid4().hex
    answer = "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(5))
    db.add(models.AuthCaptcha(
        id=ident, code_digest=dedupe_digest(key, "captcha", purpose, ident, answer),
        sent_at=now, expires_at=now + timedelta(minutes=5), attempts=0, used=False,
    ))
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"captcha_id": ident, "image": captcha_image(answer), "expires_in": 300}


def verify_captcha(db: Session, key: str, purpose: str, payload: Credentials) -> None:
    # 单次使用，通过原子更新防止并发提交复用验证码。
    row = db.get(models.AuthCaptcha, payload.captcha_id)
    claimed = db.execute(update(models.AuthCaptcha).where(
        models.AuthCaptcha.id == payload.captcha_id,
        models.AuthCaptcha.used.is_(False),
        models.AuthCaptcha.expires_at > utcnow(),
    ).values(used=True).execution_options(synchronize_session=False)).rowcount
    expected = dedupe_digest(key, "captcha", purpose, payload.captcha_id, payload.captcha.strip().upper())
    correct = row is not None and secrets.compare_digest(row.code_digest, expected)
    db.commit()
    if not claimed or not correct:
        raise ApiError("CAPTCHA_INVALID", 422, "图片验证码错误、已使用或已过期，请换一张")


def preflight(db: Session, request: Request, purpose: str, payload: Credentials) -> str:
    key = request.app.state.settings.data_encryption_key
    throttle(db, key, "submit-ip", request.client.host if request.client else "unknown", 30)
    throttle(db, key, purpose + "-account", payload.username, 5)
    verify_captcha(db, key, purpose, payload)
    return key


@router.post("/register", status_code=201)
def register(payload: Credentials, request: Request, db: Session = Depends(get_db)) -> dict:
    key = preflight(db, request, "register", payload)
    if db.scalar(select(models.User.id).where(models.User.username == payload.username)) or identity_user(db, payload.username, key):
        raise ApiError("USERNAME_TAKEN", 409, "该账号已被使用")
    user_id = str(uuid.uuid4())
    db.add(models.User(id=user_id, username="~" + uuid.uuid4().hex,
                       password_hash=hash_password(payload.password), is_active=True))
    db.flush()
    db.add(models.UserIdentity(
        user_id=user_id,
        username_digest=dedupe_digest(key, "username", payload.username),
        phone_digest=dedupe_digest(key, "phone", payload.phone),
        encrypted_identity=encrypt_json(key, {"username": payload.username, "phone": payload.phone}),
    ))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError("USERNAME_TAKEN", 409, "该账号已被使用") from None
    return {"message": "注册成功，请使用新账号登录"}


@router.post("/reset-password")
def reset_password(payload: Credentials, request: Request, db: Session = Depends(get_db)) -> dict:
    key = preflight(db, request, "reset", payload)
    identity = db.scalar(select(models.UserIdentity).where(
        models.UserIdentity.username_digest == dedupe_digest(key, "username", payload.username),
        models.UserIdentity.phone_digest == dedupe_digest(key, "phone", payload.phone),
    ))
    user = db.get(models.User, identity.user_id) if identity else None
    if user is None or not user.is_active:
        raise ApiError("RECOVERY_INVALID", 400, "账号或绑定手机号不匹配，或该账号尚未绑定手机号")
    db.execute(update(models.User).where(models.User.id == user.id).values(
        password_hash=hash_password(payload.password), failed_login_count=0, locked_until=None,
    ))
    db.execute(delete(models.UserSession).where(models.UserSession.user_id == user.id))
    db.execute(update(models.SyncToken).where(models.SyncToken.user_id == user.id).values(revoked_at=utcnow()))
    db.commit()
    return {"message": "密码已更新，请重新登录；桌面同步助手需要重新绑定"}
