#!/usr/bin/env python3
"""
Одноразовая авторизация VK ID: получает access_token + refresh_token для постинга фото на стену.

Как пользоваться:
  1. Создай приложение VK ID (id.vk.ru) с правами photos и wall, узнай client_id
     и укажи redirect URL (например https://oauth.vk.com/blank.html).
  2. Запусти:
       python scripts\vk-authorize.py new --client-id 123456 --redirect https://oauth.vk.com/blank.html
     Скрипт напечатает ссылку для браузера и сгенерирует PKCE-пару (сохранит в scripts/.vk-pkce.json).
  3. Открой ссылку, войди, разреши права. ВК кинет на redirect URL с ?payload=... (или параметрами
     code, state, device_id).
  4. Отдай скрипту весь адрес, на который тебя перекинуло:
       python scripts\vk-authorize.py finish --url "https://oauth.vk.com/blank.html?payload=..."
  5. Токены окажутся в scripts/.vk-user.json (не коммитится). Скрипт post-to-vk.py сам обновит
     access_token через refresh_token перед постингом — руками делать ничего не надо.
"""

import argparse
import base64
import hashlib
import json
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import requests

SCRIPTS_DIR = Path(__file__).resolve().parent
PKCE_PATH = SCRIPTS_DIR / ".vk-pkce.json"
USER_PATH = SCRIPTS_DIR / ".vk-user.json"
AUTHORIZE_URL = "https://id.vk.ru/authorize"
TOKEN_URL = "https://id.vk.ru/oauth2/auth"


def pkce_pair():
    verifier = secrets.token_urlsafe(64)  # 86 символов: ок (43..128)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


def cmd_new(args):
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(32)
    PKCE_PATH.write_text(
        json.dumps({"code_verifier": verifier, "state": state, "client_id": args.client_id, "redirect_uri": args.redirect},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    scopes = args.scope.replace(",", " ").strip()
    params = {
        "response_type": "code",
        "client_id": args.client_id,
        "scope": scopes,
        "redirect_uri": args.redirect,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    url = AUTHORIZE_URL + "?" + "&".join(f"{k}={quote(str(v), safe='')}" for k, v in params.items())
    print("1. Открой эту ссылку в браузере, войди и разреши права:\n")
    print(url)
    print("\n2. После редиректа скопируй ВЕСЬ адрес из адресной строки и выполни:")
    print('   python scripts/vk-authorize.py finish --url "ВСТАВЬ_АДРЕС"')


def _extract(url: str) -> dict:
    """Вытаскивает code/state/device_id из URL редиректа (payload JSON или обычные query-параметры)."""
    parsed = urlparse(url)
    q = parse_qs(parsed.query)
    payload_raw = (q.get("payload") or [None])[0]
    if payload_raw:
        try:
            return json.loads(payload_raw)
        except json.JSONDecodeError:
            pass
    # обычные query-параметры (VK ID: code_v2 отдаёт ?code=…&state=…&device_id=…)
    out = {}
    for k in ("code", "state", "device_id"):
        v = (q.get(k) or [None])[0]
        if v:
            out[k] = v
    if not out:
        # бывает, что payload приходит во фрагменте
        qf = parse_qs(parsed.fragment)
        for k in ("code", "state", "device_id"):
            v = (qf.get(k) or [None])[0]
            if v:
                out[k] = v
    return out


def cmd_finish(args):
    if not PKCE_PATH.exists():
        sys.exit("Нет scripts/.vk-pkce.json — сначала запусти vk-authorize.py new")
    pkce = json.loads(PKCE_PATH.read_text(encoding="utf-8"))
    data = _extract(args.url)
    if data.get("state") and data["state"] != pkce["state"]:
        sys.exit("state не совпадает — открой заново ссылку из шага new")
    code, device_id = data.get("code"), data.get("device_id")
    if not code or not device_id:
        sys.exit(f"В адресе нет code/device_id. Разобрано: {data}")
    resp = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": pkce["code_verifier"],
            "client_id": pkce["client_id"],
            "device_id": device_id,
            "redirect_uri": pkce["redirect_uri"],
            "state": secrets.token_urlsafe(32),
        },
        timeout=30,
    )
    tok = resp.json()
    if resp.status_code != 200 or "access_token" not in tok:
        sys.exit(f"VK ID отказал: {tok}")
    USER_PATH.write_text(json.dumps({
        "client_id": pkce["client_id"],
        "device_id": device_id,
        "access_token": tok.get("access_token"),
        "refresh_token": tok.get("refresh_token"),
        "expires_at": None,
        "scope": tok.get("scope"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print("OK: токены сохранены в scripts/.vk-user.json (в git не попадёт).")
    print("Права:", tok.get("scope"), "| user_id:", tok.get("user_id"))


def main():
    ap = argparse.ArgumentParser(description="VK ID: одноразовая авторизация для картинок в VK-постах")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("new", help="сгенерировать ссылку авторизации")
    p1.add_argument("--client-id", required=True)
    p1.add_argument("--redirect", required=True, help="доверенный redirect URL из приложения VK ID")
    p1.add_argument("--scope", default="photos wall", help="права через запятую (по умолчанию 'photos wall')")
    p1.set_defaults(func=cmd_new)

    p2 = sub.add_parser("finish", help="обменять code на токены")
    p2.add_argument("--url", required=True, help="весь URL, на который перекинуло после входа")
    p2.set_defaults(func=cmd_finish)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
