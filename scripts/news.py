# -*- coding: utf-8 -*-
"""
키워드 뉴스 (Google News RSS, 무료·키 불필요)
대시보드의 실시간 검색은 api/news.js 가 담당하고,
여기서는 config.json 의 기본 키워드를 미리 받아 data.json 에 넣어 둔다 (함수 실패 시 대체용).
"""

import email.utils
import xml.etree.ElementTree as ET
from urllib.parse import quote

import requests

LANG = {
    "ko": "hl=ko&gl=KR&ceid=KR:ko",
    "en": "hl=en-US&gl=US&ceid=US:en",
}


def rss_url(q, lang="ko", days=7):
    return f"https://news.google.com/rss/search?q={quote(f'{q} when:{days}d')}&{LANG.get(lang, LANG['ko'])}"


def parse_rss(xml_text, limit=20):
    root = ET.fromstring(xml_text)
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        src_el = it.find("source")
        source = (src_el.text or "").strip() if src_el is not None else ""
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3]
        pub = it.findtext("pubDate") or ""
        try:
            iso = email.utils.parsedate_to_datetime(pub).isoformat()
        except (TypeError, ValueError):
            iso = None
        items.append({"title": title, "link": it.findtext("link") or "", "source": source, "published": iso})
        if len(items) >= limit:
            break
    return items


def google_news(q, lang="ko", days=7, limit=20):
    r = requests.get(rss_url(q, lang, days), timeout=20,
                     headers={"User-Agent": "Mozilla/5.0 (compatible; lev-gap-dashboard/1.0)"})
    r.raise_for_status()
    return parse_rss(r.text, limit)


def collect_news(keywords, demo=False):
    out = []
    for kw in keywords:
        q, lang = (kw["q"], kw.get("lang", "ko")) if isinstance(kw, dict) else (kw, "ko")
        if demo:
            items = [{"title": f"[데모] '{q}' 관련 기사 제목 예시 {i + 1}", "link": "#",
                      "source": "데모뉴스", "published": None} for i in range(5)]
        else:
            try:
                items = google_news(q, lang)
            except Exception as e:  # noqa: BLE001
                print(f"[경고] 뉴스 '{q}' 조회 실패: {e}")
                items = []
        out.append({"q": q, "lang": lang, "items": items})
    return out
