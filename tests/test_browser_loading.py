"""Offer hydration waits stay within one navigation and never cross a CAPTCHA."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from emag_monitor.handoff import Browser
from emag_monitor.__main__ import AccessFailure


class BrowserLoadingTests(unittest.IsolatedAsyncioTestCase):
    async def test_ordinary_verification_can_finish_without_reload_or_phone_help(self):
        product={'@type':'Product','name':'Synthetic product','offers':{'price':2000,'priceCurrency':'RON'}}
        html='<script type="application/ld+json">'+json.dumps(product)+'</script>'
        browser=Browser('/tmp/synthetic-not-launched')
        async def finish(*args,**kwargs):browser.status=200
        browser.page=SimpleNamespace(url='https://www.emag.ro/synthetic/pd/TEST/',goto=AsyncMock(return_value=SimpleNamespace(status=202)),content=AsyncMock(side_effect=['<html>awswaf verification</html>',html]),wait_for_function=AsyncMock(side_effect=finish))
        self.assertEqual(await browser.fetch(browser.page.url),html)
        browser.page.goto.assert_awaited_once()
        self.assertEqual(browser.page.wait_for_function.call_args.kwargs['timeout'],15000)

    async def test_persistent_verification_is_not_claimed_to_be_a_visible_captcha(self):
        browser=Browser('/tmp/synthetic-not-launched')
        browser.page=SimpleNamespace(url='https://www.emag.ro/synthetic/pd/TEST/',goto=AsyncMock(return_value=SimpleNamespace(status=202)),content=AsyncMock(return_value='<html>awswaf verification</html>'),wait_for_function=AsyncMock())
        with self.assertRaises(AccessFailure) as error:await browser.fetch(browser.page.url)
        self.assertEqual(error.exception.kind,'verification')
        browser.page.goto.assert_awaited_once()

    async def test_verification_library_on_a_valid_product_is_not_an_access_block(self):
        product={'@type':'Product','name':'Synthetic product','offers':{'price':2000,'priceCurrency':'RON'}}
        html='<script src="https://synthetic.example.test/awswaf.js"></script><script type="application/ld+json">'+json.dumps(product)+'</script>'
        browser=Browser('/tmp/synthetic-not-launched')
        browser.page=SimpleNamespace(url='https://www.emag.ro/synthetic/pd/TEST/',goto=AsyncMock(return_value=SimpleNamespace(status=200)),content=AsyncMock(return_value=html),wait_for_function=AsyncMock())
        self.assertEqual(await browser.fetch(browser.page.url),html)
        browser.page.wait_for_function.assert_not_called()

    async def test_waits_for_delayed_offer_without_reloading(self):
        product={'@type':'Product','name':'Synthetic mini PC','offers':{'price':2000,'priceCurrency':'RON'}}
        html='<script type="application/ld+json">'+json.dumps(product)+'</script>'
        browser=Browser('/tmp/synthetic-not-launched')
        browser.page=SimpleNamespace(url='https://www.emag.ro/synthetic/pd/TEST/',goto=AsyncMock(return_value=SimpleNamespace(status=200)),content=AsyncMock(side_effect=['<html>Loading</html>',html]),wait_for_function=AsyncMock())
        self.assertEqual(await browser.fetch(browser.page.url),html)
        browser.page.goto.assert_awaited_once()
        browser.page.wait_for_function.assert_awaited_once()

    async def test_challenge_is_not_waited_or_retried(self):
        browser=Browser('/tmp/synthetic-not-launched')
        browser.page=SimpleNamespace(url='https://www.emag.ro/synthetic/pd/TEST/',goto=AsyncMock(return_value=SimpleNamespace(status=511)),content=AsyncMock(return_value='<title>eMAG Captcha</title> awswaf'),wait_for_function=AsyncMock())
        with self.assertRaises(AccessFailure):await browser.fetch(browser.page.url)
        browser.page.goto.assert_awaited_once()
        browser.page.wait_for_function.assert_not_called()

    async def test_unchallenged_unreadable_page_is_a_coverage_failure(self):
        from emag_monitor.errors import PageCoverageFailure
        browser=Browser('/tmp/synthetic-not-launched')
        browser.page=SimpleNamespace(url='https://www.emag.ro/synthetic/pd/TEST/',goto=AsyncMock(return_value=SimpleNamespace(status=200)),content=AsyncMock(return_value='<html>Unsupported product page</html>'),wait_for_function=AsyncMock())
        with self.assertRaises(PageCoverageFailure):await browser.fetch(browser.page.url)
        browser.page.goto.assert_awaited_once()
