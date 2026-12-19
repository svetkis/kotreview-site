#!/usr/bin/env python3
"""
Кросспостинг постов из src/content/posts (импорт из Telegram) на стену VK-группы.

Что делает:
  - читает Markdown-посты (frontmatter: title, date, source; картинки в теле);
  - конвертирует Markdown в plain text для VK;
  - заливает картинки как документы на стену (docs API): прямая загрузка фото и
    вложения-ссылки ключом сообщества VK запрещены;
  - публикует wall.post от имени группы (from_group=1);
  - ссылок в теле нет: «Оригинал» (t.me) уходит первым комментарием wall.createComment
    (не ушёл — добирается на следующем прогоне, до 3 раз;
    ВК режет охват постам с внешними ссылками в теле, особенно на Телеграм);
    ссылка на сайт в теле — только по явному флагу with_site_link=True;
  - помечает отправленные посты в scripts/.vk-state.json (повторно не отправляет).

Настройка (scripts/.env, не коммитится):
  VK_GROUP_ID=kot_review          — числовой ID группы или короткое имя (без минуса)
  VK_COMMUNITY_TOKEN=...          — ключ доступа сообщества с правами «Стена» и «Документы»
  SITE_URL=https://kotreview.ru   (опционально)

Картинки как ФОТО (видно в ленте): нужен пользовательский токен VK ID —
  python scripts/vk-authorize.py new --client-id ... --redirect ...
  python scripts/vk-authorize.py finish --url "адрес после редиректа"
     В приложении VK ID нужно право photos; без него скрипт честно уходит
     на документ-плашку.
Токены лягут в scripts/.vk-user.json; скрипт обновит access_token сам через refresh_token.
Без него фото грузятся как документ (ВК показывает файлом-плашкой), потому что
photos.getWallUploadServer с ключом сообщества недоступен (VK error 27).

Запуск:
  python scripts/post-to-vk.py --dry-run          # показать, что уйдёт в VK
  python scripts/post-to-vk.py                    # отправить до 3 новых постов
  python scripts/post-to-vk.py --limit 10         # отправить до 10
  python scripts/post-to-vk.py --slug питер       # один конкретный пост по части slug
  python scripts/post-to-vk.py --since 2026-09-01 # только посты с этой даты

VK ограничивает частоту wall.post, поэтому между постами пауза 3 секунды.
"""

import argparse
import io
import json
import re
import sys
import time
from pathlib import Path

import requests

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
POSTS_DIR = PROJECT_ROOT / "src" / "content" / "posts"
PUBLIC_DIR = PROJECT_ROOT / "public"
STATE_PATH = Path(__file__).resolve().parent / ".vk-state.json"
ENV_PATH = Path(__file__).resolve().parent / ".env"

VK_API = "https://api.vk.com/method/"
VK_API_VERSION = "5.199"
PAUSE_BETWEEN_POSTS = 3.0


def load_env() -> dict[str, str]:
    env = {"SITE_URL": "https://kotreview.ru"}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            env[key.strip()] = value.strip().strip('"').strip("'")
    return env


class VkError(RuntimeError):
    def __init__(self, method: str, code, msg):
        super().__init__(f"VK {method}: [{code}] {msg}")
        self.code = code


def vk_call(token: str, method: str, **params) -> dict:
    params = {k: v for k, v in params.items() if v is not None}
    params["access_token"] = token
    params["v"] = VK_API_VERSION
    resp = requests.post(VK_API + method, data=params, timeout=60)
    resp.raise_for_status()
    data = resp.json()
    if "error" in data:
        err = data["error"]
        raise VkError(method, err.get("error_code"), err.get("error_msg"))
    return data["response"]


def parse_frontmatter(text: str) -> tuple[dict, str]:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.DOTALL)
    if not m:
        return {}, text
    meta: dict = {}
    for line in m.group(1).splitlines():
        kv = re.match(r"^(\w+):\s*(.*)$", line)
        if kv:
            meta[kv.group(1)] = kv.group(2).strip().strip('"')
    return meta, m.group(2)


def extract_images(body: str) -> tuple[list[str], str]:
    """Вырезает markdown-картинки, возвращает (список путей, текст без них)."""
    paths: list[str] = []

    def _grab(m: re.Match) -> str:
        paths.append(m.group(1))
        return ""

    text = re.sub(r"!\[[^\]]*\]\(([^)]+)\)", _grab, body)
    return paths, text


def markdown_to_plain(text: str) -> str:
    # Код — просто убрать бэктики
    text = re.sub(r"`([^`]+)`", r"\1", text)
    # Ссылки: [текст](url) -> текст (url); если текст и url совпадают — просто url
    def _link(m: re.Match) -> str:
        label, url = m.group(1), m.group(2)
        return url if label.strip() == url.strip() else f"{label} ({url})"

    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _link, text)
    # Зачёркивание
    text = re.sub(r"~~([^~]+)~~", r"\1", text)
    # Жирный/курсив
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", text)
    text = re.sub(r"__([^_]+)__", r"\1", text)
    # Заголовки
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    # Списки: "- " -> "• "
    text = re.sub(r"^\s*[-•]\s+", "• ", text, flags=re.MULTILINE)
    # Схлопнуть 3+ перевода строк
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def build_message(meta: dict, body: str, slug: str, site_url: str, with_site_link: bool = False) -> str:
    """Текст поста для стены VK.

    ВК режет охват постам с внешними ссылками в теле (особенно на Телеграм),
    поэтому никаких ссылок в теле нет: «Оригинал» уходит в первый комментарий
    (build_comment). Ссылка на сайт в теле — по явному флагу, не по умолчанию.
    """
    title = meta.get("title", "")
    plain = markdown_to_plain(body)
    parts = []
    if title:
        parts.append(title)
    if plain and plain != title:
        parts.append(plain)
    if with_site_link:
        parts.append(f"—\nПодробнее: {site_url}/posts/{slug}/")
    return "\n\n".join(parts)


def build_comment(meta: dict) -> str:
    """Первый комментарий под постом: ссылка на оригинал в TG."""
    source = meta.get("source", "")
    return f"Оригинал: {source}" if source else ""


USER_TOKEN_PATH = Path(__file__).resolve().parent / ".vk-user.json"
VK_ID_TOKEN_URL = "https://id.vk.ru/oauth2/auth"


def load_user_token() -> dict | None:
    """Пользовательский токен VK ID (script vk-authorize.py). None, если не настроен."""
    if not USER_TOKEN_PATH.exists():
        return None
    try:
        return json.loads(USER_TOKEN_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def refresh_user_token(ut: dict) -> dict:
    """Обновляет access_token по refresh_token; сохраняет новую пару в .vk-user.json."""
    resp = requests.post(
        VK_ID_TOKEN_URL,
        data={
            "grant_type": "refresh_token",
            "refresh_token": ut.get("refresh_token", ""),
            "client_id": ut.get("client_id", ""),
            "device_id": ut.get("device_id", ""),
            "state": "".join(__import__("secrets").choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(32)),
        },
        timeout=30,
    )
    data = resp.json() if resp.text.strip().startswith("{") else {}
    if "access_token" not in data:
        raise VkError("vk-id.refresh", 0, f"не удалось обновить user token: {data or resp.text[:120]}")
    ut = {**ut, "access_token": data["access_token"], "refresh_token": data.get("refresh_token", ut.get("refresh_token")),
          "scope": data.get("scope", ut.get("scope"))}
    USER_TOKEN_PATH.write_text(json.dumps(ut, ensure_ascii=False, indent=2), encoding="utf-8")
    return ut


def ensure_user_token(ut: dict) -> dict:
    """Перед постингом: пробуем access_token на лёгком вызове; если протух — refresh."""
    def probe(tok):
        # проверить живость токена: wall.get (доступен с user-токеном) — err 5 = невалидный токен
        r = requests.post(VK_API + "users.get", data={"access_token": tok, "v": VK_API_VERSION}, timeout=30).json()
        return "error" not in r

    if ut.get("access_token") and probe(ut["access_token"]):
        return ut
    return refresh_user_token(ut)


def upload_photo_user(user_token: str, group_id: int, image_path: Path, retries: int = 4) -> str:
    """Заливает фото как ФОТО на стену группы через пользовательский токен (видно в ленте)."""
    last_err = "unknown"
    for attempt in range(retries):
        try:
            server = requests.post(VK_API + "photos.getWallUploadServer",
                                   data={"access_token": user_token, "v": VK_API_VERSION, "group_id": group_id},
                                   timeout=60).json()
            if "error" in server:
                raise VkError("photos.getWallUploadServer", server["error"].get("error_code"), server["error"].get("error_msg"))
            with open(image_path, "rb") as f:
                up = requests.post(server["response"]["upload_url"], files={"photo": (image_path.name, f)}, timeout=120)
            up.raise_for_status()
            data = up.json() if up.text.strip().startswith("{") else {}
            saved = requests.post(VK_API + "photos.saveWallPhoto",
                                  data={"access_token": user_token, "v": VK_API_VERSION, "group_id": group_id,
                                        "server": data.get("server"), "photo": data.get("photo"), "hash": data.get("hash")},
                                  timeout=60).json()
            if "error" in saved:
                raise VkError("photos.saveWallPhoto", saved["error"].get("error_code"), saved["error"].get("error_msg"))
            item = (saved["response"] or [{}])[0]
            return f"photo{item['owner_id']}_{item['id']}"
        except (requests.RequestException, KeyError, IndexError, ValueError) as e:
            last_err = str(e)
        time.sleep(4)
    raise VkError("photos.upload", 0, f"не удалось загрузить {image_path.name} за {retries} попыток: {last_err}")


def upload_photo(token: str, group_id: int, image_path: Path, retries: int = 4, user_token: str | None = None) -> str:
    """Загружает фото на стену группы.

    Если есть пользовательский токен VK ID (scripts/.vk-user.json) — грузит настоящим фото
    (photo<owner>_<id>, видно в ленте). Иначе — документом (doc…, ВК показывает файлом-плашкой),
    потому что photos.getWallUploadServer с ключом сообщества недоступен (VK error 27).
    """
    if user_token:
        return upload_photo_user(user_token, group_id, image_path, retries)

    last_err = "unknown"
    for attempt in range(retries):
        try:
            server = vk_call(token, "docs.getWallUploadServer", group_id=group_id)
            with open(image_path, "rb") as f:
                up = requests.post(
                    server["upload_url"],
                    files={"file": (image_path.name, f)},
                    timeout=120,
                )
            up.raise_for_status()
            data = up.json() if up.text.strip().startswith("{") else {}
            file_ref = data.get("file")
            if not file_ref:
                last_err = data.get("error_descr") or data.get("error") or up.text[:80]
                raise RuntimeError(last_err)
            saved = vk_call(token, "docs.save", file=file_ref, group_id=group_id)
            doc = saved.get("doc") or saved[0]
            return f"doc{doc['owner_id']}_{doc['id']}"
        except (requests.RequestException, RuntimeError, KeyError, IndexError, ValueError) as e:
            last_err = str(e)
        time.sleep(4)
    raise VkError("docs.upload", 0, f"не удалось загрузить {image_path.name} за {retries} попыток: {last_err}")


def has_photos_scope(ut: dict) -> bool:
    """Есть ли у user-токена право photos (scope через пробел; пустой — считаем неизвестным и пробуем)."""
    scope = str(ut.get("scope") or "").strip()
    return not scope or "photos" in scope.split()


def retry_comments(posts: list[dict], state: dict, token: str, group_id: int, max_tries: int = 3) -> None:
    """Добирает «Оригинал» под постами, где комментарий не ушёл (state: comment False)."""
    for p in posts:
        entry = state.get(p["meta"]["source"])
        if not entry or entry.get("comment") is not False:
            continue
        if entry.get("comment_tries", 0) >= max_tries:
            continue
        entry["comment_tries"] = entry.get("comment_tries", 0) + 1
        text = build_comment(p["meta"])
        try:
            vk_call(token, "wall.createComment", owner_id=-group_id, post_id=entry["post_id"],
                    from_group=1, message=text)
            entry["comment"] = True
            print(f"  ✓ комментарий «Оригинал» добавлен: {p['slug']}")
        except (VkError, requests.RequestException) as ce:
            print(f"  ! Комментарий «Оригинал» снова не ушёл ({p['slug']}, попытка {entry['comment_tries']}): {ce}")
        time.sleep(PAUSE_BETWEEN_POSTS)
    save_state(state)


def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {}


def save_state(state: dict) -> None:
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def collect_posts() -> list[dict]:
    posts = []
    for path in sorted(POSTS_DIR.glob("*.md")):
        meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        if not meta or not meta.get("source"):
            continue
        image_paths, body_wo_images = extract_images(body)
        posts.append({
            "slug": path.stem,
            "meta": meta,
            "body": body_wo_images,
            "images": image_paths,
            "date": meta.get("date", ""),
        })
    posts.sort(key=lambda p: p["date"])
    return posts


def main() -> int:
    parser = argparse.ArgumentParser(description="Кросспостинг постов в VK-группу")
    parser.add_argument("--limit", type=int, default=3, help="сколько новых постов отправить (по умолчанию 3)")
    parser.add_argument("--all", action="store_true", help="игнорировать лимит")
    parser.add_argument("--slug", help="отправить конкретный пост (подстрока slug/файла)")
    parser.add_argument("--since", help="только посты с даты YYYY-MM-DD (включительно)")
    parser.add_argument("--dry-run", action="store_true", help="показать текст постов без отправки")
    parser.add_argument("--check", action="store_true", help="проверить токен и группу, ничего не отправляя")
    args = parser.parse_args()

    env = load_env()
    token = env.get("VK_COMMUNITY_TOKEN", "")
    group_id_raw = env.get("VK_GROUP_ID", "")
    site_url = env.get("SITE_URL", "https://kotreview.ru").rstrip("/")

    posts = collect_posts()
    state = load_state()

    if args.slug:
        candidates = [p for p in posts if args.slug.lower() in p["slug"].lower()]
        if not candidates:
            print(f"Пост со slug «{args.slug}» не найден.")
            return 1
        queue = candidates
    else:
        queue = [p for p in posts if p["meta"]["source"] not in state]
        if args.since:
            queue = [p for p in queue if p["date"] >= args.since]
        if not args.all:
            queue = queue[: max(args.limit, 0)]

    if not queue:
        print("Нет новых постов для отправки.")
        return 0

    if args.dry_run:
        for p in queue:
            msg = build_message(p["meta"], p["body"], p["slug"], site_url)
            comment = build_comment(p["meta"])
            print("=" * 60)
            print(f"[DRY] {p['slug']} ({p['date']}), фото: {len(p['images'])}")
            print("-" * 60)
            print(msg)
            print(f"Длина текста: {len(msg)} симв.")
            if comment:
                print(f"[Комментарий 1]: {comment}")
        print("=" * 60)
        print(f"Итого к отправке: {len(queue)} (dry-run, ничего не отправлено)")
        return 0

    if not token or not group_id_raw:
        print("Нет настроек VK. Заполни scripts/.env:")
        print("  VK_GROUP_ID=<числовой id группы или короткое имя, например kot_review>")
        print("  VK_COMMUNITY_TOKEN=<ключ сообщества с правами «Стена» и «Документы»>")
        return 1

    # VK_GROUP_ID может быть числовым id или коротким именем (kot_review) — резолвим через API
    try:
        info = vk_call(token, "groups.getById", group_id=group_id_raw.lstrip("-"))
        group = info["groups"][0]
        group_id = abs(int(group["id"]))
        print(f"Группа: {group['name']} (id={group_id})")
    except (VkError, KeyError, IndexError, ValueError) as e:
        print(f"Не удалось проверить группу/токен: {e}")
        return 1

    if args.check:
        print("Токен работает, группа найдена. Можно отправлять: python scripts/post-to-vk.py --dry-run")
        return 0

    sent = 0
    failed = 0
    upload_available = True  # станет False, если ключ сообщества не может заливать фото (VK error 27)

    # Пользовательский токен VK ID (scripts/.vk-user.json): с ним фото уходят как photo<id> (видно в ленте).
    # Нет — падаем на doc-чип через ключ сообщества. Обновляем через refresh_token, если протух.
    user_tok = load_user_token()
    user_token = None
    if user_tok:
        try:
            user_tok = ensure_user_token(user_tok)
            user_token = user_tok["access_token"]
            if has_photos_scope(user_tok):
                print("  user-токен VK ID: право photos есть — пробуем грузить фото")
            else:
                # токен живой, но права photos нет (VK ID не выдал расширенные) — даже не пробуем
                print("  ! user-токен без права photos — фото пойдут документом (плашки).")
                print("    Чтобы были фото в ленте: выдай право photos в приложении VK ID и повтори vk-authorize.py")
                user_token = None
        except (VkError, requests.RequestException) as e:
            print(f"  ! user token не обновился ({e}) — фото пойдут документом (чипом)")

    for i, p in enumerate(queue):
        try:
            attachments = []
            photo_kind = None  # "photo" | "doc" — чем реально ушли вложения этого поста
            for img in p["images"]:
                if not upload_available:
                    break
                local = PUBLIC_DIR / img.lstrip("/")
                if not local.exists():
                    print(f"  ! Картинка не найдена, пропускаю: {local}")
                    continue
                if user_token:
                    try:
                        attachments.append(upload_photo(token, group_id, local, user_token=user_token))
                        photo_kind = "photo"
                    except VkError as e:
                        if e.code in (7, 15):
                            # user-токен есть, но права photos нет (VK ID не выдал расширенные доступы) —
                            # откатываемся на doc-чип через ключ сообщества на всё оставшееся время
                            print(f"  ! user-токен без права photos ({e}) — фото пойдут документом (плашки)")
                            user_token = None
                        else:
                            # токен протух — один refresh и повтор
                            try:
                                user_tok = refresh_user_token(user_tok)
                                user_token = user_tok["access_token"]
                                attachments.append(upload_photo(token, group_id, local, user_token=user_token))
                                photo_kind = "photo"
                            except (VkError, requests.RequestException) as e2:
                                print(f"  ! user token не сработал ({e2}) — откат на документ")
                                user_token = None
                if not user_token and upload_available:
                    try:
                        attachments.append(upload_photo(token, group_id, local))
                        photo_kind = "doc"
                    except VkError as e:
                        if e.code == 15 or e.code == 27:
                            upload_available = False
                            attachments = []
                            print(f"  ! Загрузка фото недоступна ({e}) —")
                            print("    посты пойдут текстом. Проверь раздел «Документы» в группе и право в ключе.")
                        else:
                            raise
            # VK позволяет максимум 10 вложений на пост — лишние отрезаем
            if len(attachments) > 10:
                attachments = attachments[:10]
                print(f"  ! Больше 10 картинок — приложил первые 10, остальные — на сайте")
            # В теле ссылок нет (ни на сайт, ни на TG): только текст + приложенные фото.
            if attachments:
                kind = "фото, видны в ленте" if photo_kind == "photo" else "документы (плашки)"
                print(f"  вложения: {len(attachments)} {kind}")
            msg = build_message(p["meta"], p["body"], p["slug"], site_url)
            final_attachments = ",".join(attachments) if attachments else None
            resp = vk_call(
                token,
                "wall.post",
                owner_id=-group_id,
                from_group=1,
                message=msg,
                attachments=final_attachments,
            )
            post_id = resp.get("post_id")
            # Ссылка на оригинал — в первый комментарий (в теле внешние ссылки режут охват)
            comment_text = build_comment(p["meta"])
            comment_ok = False
            if comment_text and post_id:
                try:
                    vk_call(
                        token,
                        "wall.createComment",
                        owner_id=-group_id,
                        post_id=post_id,
                        from_group=1,
                        message=comment_text,
                    )
                    comment_ok = True
                except (VkError, requests.RequestException) as ce:
                    print(f"  ! Комментарий не ушёл ({ce}) — «Оригинал» доберу на следующем прогоне")
            state[p["meta"]["source"]] = {
                "post_id": post_id,
                "posted_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "comment": comment_ok,
            }
            save_state(state)
            print(f"  ✓ {p['slug']} -> https://vk.com/wall-{group_id}_{post_id}")
            sent += 1
        except (VkError, requests.RequestException, OSError) as e:
            print(f"  ✗ {p['slug']}: {e}")
            failed += 1
            if sent == 0 and i == 0:
                print("Первая же отправка не удалась — останавливаюсь, проверь настройки/права токена.")
                return 1
        if i < len(queue) - 1:
            time.sleep(PAUSE_BETWEEN_POSTS)

    # «Оригинал» под постами, где комментарий когда-то не ушёл
    retry_comments(posts, state, token, group_id)

    print(f"\nГотово: отправлено {sent}, ошибок {failed}.")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
