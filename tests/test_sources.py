import asyncio

import sources


def test_get_source_variants():
    assert isinstance(sources.get_source("fighttime"), sources.FightTimeSource)
    multi = sources.get_source(["fighttime"])
    assert isinstance(multi, sources.FightTimeSource)


def test_multi_source_dispatch_and_error_isolation():
    class Bad:
        async def get_latest_links(self, session):
            raise RuntimeError("boom")

    class Good:
        async def get_latest_links(self, session):
            return [{"url": "https://t.me/chan/9", "title": "t"}]

        def handles(self, url):
            return url.startswith("https://t.me/chan/")

        async def scrape_article(self, session, url):
            return "scraped"

    multi = sources.MultiSource([Bad(), Good()])
    assert asyncio.run(multi.get_latest_links(None)) == [{"url": "https://t.me/chan/9", "title": "t"}]
    assert asyncio.run(multi.scrape_article(None, "https://t.me/chan/9")) == "scraped"
