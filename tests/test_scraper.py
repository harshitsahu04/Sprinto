from __future__ import annotations

from datetime import timezone

import httpx
import pytest

from app.scraper import (
    clean_html,
    extract_emails,
    fetch_article,
    parse_date,
    parse_feed,
)

RSS_FIXTURE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>TechCrunch</title>
    <item>
      <title>Acme raises $20M Series A to automate compliance</title>
      <link>https://techcrunch.com/2026/12/10/acme-series-a/</link>
      <pubDate>Thu, 10 Dec 2026 12:30:00 +0000</pubDate>
      <description><![CDATA[<p>Acme is a <strong>B2B SaaS</strong> platform for security teams.</p>]]></description>
      <content:encoded><![CDATA[<p>Longer article body about Acme.</p>]]></content:encoded>
    </item>
    <item>
      <title>Why this founder wakes up at 5am</title>
      <link>https://techcrunch.com/2026/12/11/founder-routine/</link>
      <pubDate>Fri, 11 Dec 2026 08:00:00 +0000</pubDate>
      <description>Not a funding story.</description>
    </item>
  </channel>
</rss>
"""

GOOGLE_RSS_FIXTURE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Funding - Google News</title>
    <item>
      <title>FinEdge raises $12M in Series B - The Economic Times</title>
      <link>https://news.google.com/rss/articles/CBMi123</link>
      <pubDate>Mon, 15 Dec 2026 06:00:00 GMT</pubDate>
      <description>FinEdge is a B2B SaaS platform. FinEdge raises $12M.</description>
      <source url="https://economictimes.indiatimes.com">The Economic Times</source>
    </item>
  </channel>
</rss>
"""


def test_clean_html_keeps_article_paragraphs_and_removes_navigation_scripts_and_duplicates():
    html = """
    <html>
      <head><script>window.track = 1;</script><style>.x{color:red}</style></head>
      <body>
        <nav><a href="/">Home</a><a href="/pricing">Pricing</a></nav>
        <header><a href="/login">Login</a></header>
        <main>
          <article>
            <h1>Acme raises $20M Series A</h1>
            <p>Acme is a B2B SaaS platform that helps software teams manage security questionnaires and compliance.</p>
            <p>Acme is a B2B SaaS platform that helps software teams manage security questionnaires and compliance.</p>
            <p>Short line.</p>
            <p>The company plans to hire engineers and expand its enterprise customer base over the next year.</p>
            <div class="cookie-banner">We use cookies to improve your experience. Accept all cookies.</div>
          </article>
        </main>
        <footer>Copyright Acme 2026. All rights reserved.</footer>
      </body>
    </html>
    """

    text = clean_html(html, max_chars=1000)

    assert "Acme raises $20M Series A" in text
    assert "B2B SaaS platform" in text
    assert "expand its enterprise customer base" in text
    assert "window.track" not in text
    assert "Pricing" not in text
    assert "All rights reserved" not in text
    assert "cookies" not in text.lower()
    assert text.count("Acme is a B2B SaaS platform") == 1
    assert "Short line." not in text


def test_clean_html_keeps_article_inside_layout_wrapper_with_sidebar_in_class_name():
    html = """
    <html><body>
      <article>
        <div class="inc42-primary single-with-sidebar large-8">
          <h1>House of brands Kharesiya raises ₹20 Cr</h1>
          <p>House of brands Kharesiya has raised ₹20 Cr in its first institutional round from new investors.</p>
          <p>The funding will support product and distribution expansion after years of financing growth internally.</p>
        </div>
      </article>
    </body></html>
    """

    text = clean_html(html, max_chars=2000)

    assert "Kharesiya has raised" in text
    assert "product and distribution expansion" in text


def test_clean_html_caps_output_length():
    html = "<article>" + " ".join(f"<p>Paragraph number {i} has enough words to pass the filter easily.</p>" for i in range(60)) + "</article>"
    text = clean_html(html, max_chars=300)
    assert len(text) <= 300
    assert text.endswith("…") or len(text) < 300


def test_fetch_article_uses_final_url_and_extracts_main_links():
    article_html = """
    <html><body>
      <nav><a href="https://twitter.com/acme">Twitter</a></nav>
      <article>
        <h1>Acme raises $20M Series A</h1>
        <p>Acme is a B2B SaaS platform that helps software teams manage security questionnaires and compliance.</p>
        <p>Read more on the <a href="https://www.acme.com/about">Acme website</a>.</p>
      </article>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "techcrunch.com" and request.url.scheme == "http":
            return httpx.Response(301, headers={"location": "https://techcrunch.com/2026/12/10/acme-series-a/"})
        return httpx.Response(200, text=article_html, headers={"content-type": "text/html; charset=utf-8"})

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        article = fetch_article(client, "http://techcrunch.com/2026/12/10/acme-series-a/", max_chars=2000)

    assert article.final_url == "https://techcrunch.com/2026/12/10/acme-series-a/"
    assert "B2B SaaS platform" in article.text
    assert ("https://www.acme.com/about", "Acme website") in article.links
    assert ("https://twitter.com/acme", "Twitter") not in article.links


def test_extract_emails_returns_unique_lowercase_public_addresses():
    text = "Contact press@acme.com or sales@acme.com. Press: PRESS@acme.com. Ignore noreply@example.com."
    assert extract_emails(text) == ["press@acme.com", "sales@acme.com"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Acme raises $20M Series A to automate compliance", True),
        ("House Of Brands Kharesiya Raises ₹20 Cr From FAAD", True),
        ("OldCo secures investment for its retail stores", True),
        ("Acme announces $20M Series A funding", True),
        ("Why this founder wakes up at 5am", False),
        ("Not a funding story.", False),
        ("Earendil releases Pi Roam, an open source agentic operating system", False),
        ("BharatPe Secures RBI Approval For Payment Aggregation", False),
        ("US states secure $59M from AT&T after dual breaches", False),
    ],
)
def test_is_funding_story_requires_a_funding_event(text, expected):
    from app.qualifier import is_funding_story

    assert is_funding_story(text) is expected


def test_parse_feed_reads_rss_items_and_cleans_descriptions():
    items = parse_feed(RSS_FIXTURE, source="techcrunch")

    assert len(items) == 2
    first = items[0]
    assert first.source == "techcrunch"
    assert first.title == "Acme raises $20M Series A to automate compliance"
    assert first.url == "https://techcrunch.com/2026/12/10/acme-series-a/"
    assert first.snippet == "Acme is a B2B SaaS platform for security teams."
    assert first.published_at.tzinfo is None
    assert first.published_at == first.published_at.replace(tzinfo=timezone.utc).replace(tzinfo=None)


def test_parse_feed_reads_google_news_rss():
    items = parse_feed(GOOGLE_RSS_FIXTURE, source="google_news")
    assert len(items) == 1
    assert items[0].title == "FinEdge raises $12M in Series B - The Economic Times"
    assert items[0].source == "google_news"
    assert items[0].url.startswith("https://news.google.com/rss/articles/")


def test_parse_date_handles_rfc822_iso_and_garbage():
    assert parse_date("Thu, 10 Dec 2026 12:30:00 +0000").year == 2026
    assert parse_date("2026-12-10T12:30:00Z") == parse_date("2026-12-10T12:30:00+00:00")
    assert parse_date("not a date") is None
    assert parse_date(None) is None


def test_parse_feed_rejects_malformed_xml():
    with pytest.raises(ValueError):
        parse_feed("<rss><channel><item>", source="techcrunch")
