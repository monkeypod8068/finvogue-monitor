"""「記事・投稿」ページ(posts.html)のデータ posts.json を作る。

- note: 公式のRSSから記事の一覧を取り、見出し画像を assets/note/ に縮小して保存する
- X   : x_posts.txt に書いた投稿の本文を、Xの公式oEmbed(認証不要)から取る

使い方: python scripts/update_posts.py [追加するXの投稿URL]
取得に失敗したときは前回の内容を残すので、一時的な不調でページが空になることはない。
"""
from __future__ import annotations

import datetime as dt
import html
import io
import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "posts.json"
X_LIST = ROOT / "x_posts.txt"
THUMBS = ROOT / "assets" / "note"
RSS_URL = "https://note.com/finvogue/rss"
JST = dt.timezone(dt.timedelta(hours=9))
NOTE_LINK = re.compile(r"https://note\.com/finvogue/n/(n[0-9a-z]+)")
X_LINK = re.compile(r"https://(?:www\.|mobile\.)?(?:x|twitter)\.com/finvogue_jp/status/(\d{10,20})", re.I)


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "FinVogue-site-updater/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


class Paragraphs(HTMLParser):
    """<p>の中の文字だけを段落ごとに取り出す（<br>は改行にする）"""

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.on = False

    def handle_starttag(self, tag, attrs):
        if tag == "p":
            self.on = True
            self.out.append("")
        elif tag == "br" and self.on:
            self.out[-1] += "\n"

    def handle_endtag(self, tag):
        if tag == "p":
            self.on = False

    def handle_data(self, data):
        if self.on:
            self.out[-1] += data


def paragraphs(src: str) -> list[str]:
    p = Paragraphs()
    p.feed(src)
    return [t.strip() for t in p.out if t.strip()]


def excerpt(src: str, n: int = 90) -> str:
    text = re.sub(r"\s+", "", " ".join(paragraphs(src))) if src else ""
    text = text.replace("続きをみる", "")
    return text if len(text) <= n else text[:n] + "…"


def save_thumb(url: str, key: str) -> str:
    """見出し画像を縮小して保存し、サイト内のパスを返す（保存済みなら取り直さない）"""
    path = THUMBS / f"{key}.jpg"
    if not path.exists():
        if not url.startswith("https://assets.st-note.com/"):
            return ""
        from PIL import Image
        img = Image.open(io.BytesIO(get(url))).convert("RGB")
        img.thumbnail((640, 640))
        THUMBS.mkdir(parents=True, exist_ok=True)
        img.save(path, quality=84)
    return path.relative_to(ROOT).as_posix()


def parse_rss(raw: bytes) -> list[dict]:
    items = []
    for it in ET.fromstring(raw).iter("item"):
        m = NOTE_LINK.match((it.findtext("link") or "").strip())
        if not m:
            continue
        thumb = next((c.text or c.get("url") or "" for c in it if c.tag.endswith("}thumbnail")), "")
        items.append({
            "type": "note", "id": m[1], "url": m[0],
            "date": parsedate_to_datetime(it.findtext("pubDate")).astimezone(JST).isoformat(timespec="minutes"),
            "title": (it.findtext("title") or "").strip(),
            "text": excerpt(it.findtext("description") or ""),
            "thumb": thumb.strip(),
        })
    return items


def update_note(old: list[dict]) -> list[dict]:
    known = {i["id"]: i for i in old}
    try:
        fresh = parse_rss(get(RSS_URL))
    except Exception as e:  # noqa: BLE001
        print(f"::warning::noteのRSSを取得できませんでした（前回の内容を残します）: {e}")
        return old
    for it in fresh:
        try:
            it["image"] = save_thumb(it.pop("thumb"), it["id"])
        except Exception as e:  # noqa: BLE001
            it.pop("thumb", None)
            it["image"] = ""
            print(f"::warning::見出し画像を保存できませんでした {it['id']}: {e}")
        known[it["id"]] = it   # RSSは新しい記事だけなので、古い記事は前回の分を残す
    return list(known.values())


def x_date(post_id: str) -> str:
    """投稿IDに含まれる投稿日時を取り出す"""
    ms = (int(post_id) >> 22) + 1288834974657
    return dt.datetime.fromtimestamp(ms / 1000, JST).isoformat(timespec="minutes")


def x_text(oembed_html: str) -> str:
    text = "\n".join(paragraphs(oembed_html)[:1])
    text = re.sub(r"(?:https?://t\.co/\S+|pic\.(?:twitter|x)\.com/\S+)", "", text)
    text = re.sub(r"\n?推移と分析\s*👇\s*$", "", text.strip())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def update_x(old: list[dict]) -> list[dict]:
    known = {i["id"]: i for i in old}
    ids = []
    for line in X_LIST.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = X_LINK.match(line)
        if not m:
            print(f"::warning::x_posts.txt に @finvogue_jp の投稿URLではない行があります: {line}")
        elif m[1] not in ids:
            ids.append(m[1])
    items = []
    for i in ids:
        if known.get(i, {}).get("text"):
            items.append(known[i])
            continue
        url = f"https://x.com/finvogue_jp/status/{i}"
        q = urllib.parse.urlencode({"url": url, "omit_script": "1", "dnt": "1", "lang": "ja"})
        try:
            text = x_text(json.loads(get("https://publish.x.com/oembed?" + q))["html"])
        except Exception as e:  # noqa: BLE001
            print(f"::warning::Xの投稿を取得できませんでした（次回また試します） {url}: {e}")
            continue
        items.append({"type": "x", "id": i, "url": url, "date": x_date(i), "text": text})
    return items


def add_x(url: str) -> None:
    m = X_LINK.match(url.strip())
    if not m:
        raise SystemExit("@finvogue_jp の投稿URLを入れてください（例: https://x.com/finvogue_jp/status/123...）")
    body = X_LIST.read_text(encoding="utf-8")
    if m[1] not in body:
        X_LIST.write_text(body.rstrip("\n") + f"\nhttps://x.com/finvogue_jp/status/{m[1]}\n", encoding="utf-8")


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1].strip():
        add_x(sys.argv[1])
    old = json.loads(OUT.read_text(encoding="utf-8"))["items"] if OUT.exists() else []
    items = update_note([i for i in old if i["type"] == "note"]) + update_x([i for i in old if i["type"] == "x"])
    items.sort(key=lambda i: i["date"], reverse=True)
    OUT.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"[ok] note {sum(i['type'] == 'note' for i in items)}件 / X {sum(i['type'] == 'x' for i in items)}件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
