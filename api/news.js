// Vercel 서버리스 함수: /api/news?q=키워드&lang=ko|en&days=7
// Google News RSS를 서버에서 받아 JSON으로 돌려준다 (브라우저에서 직접 받으면 CORS로 막힘)

const LANG = {
  ko: 'hl=ko&gl=KR&ceid=KR:ko',
  en: 'hl=en-US&gl=US&ceid=US:en',
};

const decode = (s) => s
  .replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1')
  .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
  .replace(/&#39;/g, "'").replace(/&apos;/g, "'").replace(/&amp;/g, '&')
  .trim();

const tag = (block, name) => {
  const m = block.match(new RegExp(`<${name}[^>]*>([\\s\\S]*?)</${name}>`));
  return m ? decode(m[1]) : '';
};

function parseRss(xml, limit = 20) {
  const items = [];
  for (const m of xml.matchAll(/<item>([\s\S]*?)<\/item>/g)) {
    const b = m[1];
    const source = tag(b, 'source');
    let title = tag(b, 'title');
    if (source && title.endsWith(` - ${source}`)) title = title.slice(0, -(source.length + 3));
    const pub = tag(b, 'pubDate');
    const d = pub ? new Date(pub) : null;
    items.push({ title, link: tag(b, 'link'), source,
      published: d && !isNaN(d) ? d.toISOString() : null });
    if (items.length >= limit) break;
  }
  return items;
}

async function handler(req, res) {
  const url = new URL(req.url, 'http://localhost');
  const q = (url.searchParams.get('q') || '').trim().slice(0, 100);
  const lang = LANG[url.searchParams.get('lang')] ? url.searchParams.get('lang') : 'ko';
  const days = Math.min(30, Math.max(1, parseInt(url.searchParams.get('days') || '7', 10) || 7));
  if (!q) {
    res.statusCode = 400;
    res.setHeader('Content-Type', 'application/json; charset=utf-8');
    return res.end(JSON.stringify({ error: 'q(키워드)를 입력하세요.' }));
  }
  try {
    const rss = `https://news.google.com/rss/search?q=${encodeURIComponent(`${q} when:${days}d`)}&${LANG[lang]}`;
    const r = await fetch(rss, { headers: { 'User-Agent': 'Mozilla/5.0 (compatible; lev-gap-dashboard/1.0)' } });
    if (!r.ok) throw new Error(`Google News 응답 ${r.status}`);
    const items = parseRss(await r.text());
    res.statusCode = 200;
    res.setHeader('Content-Type', 'application/json; charset=utf-8');
    res.setHeader('Cache-Control', 's-maxage=600, stale-while-revalidate=1800');
    res.end(JSON.stringify({ q, lang, days, items }));
  } catch (e) {
    res.statusCode = 502;
    res.setHeader('Content-Type', 'application/json; charset=utf-8');
    res.end(JSON.stringify({ error: String(e.message || e) }));
  }
}

module.exports = handler;
module.exports.parseRss = parseRss;
