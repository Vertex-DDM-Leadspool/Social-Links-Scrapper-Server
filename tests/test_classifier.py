"""Unit tests for the Medicare vs Medicare Advantage website text classifier and scraper text collection."""

import asyncio
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, str(Path(__file__).parent.parent.resolve()))

from classifier import (
    LABEL_MEDICARE,
    LABEL_MEDICARE_ADVANTAGE,
    LABEL_NON_MEDICARE,
    LABEL_UNCLASSIFIED,
    MedicareTextClassifier,
)
from scraper import SiteCrawler, SiteTarget, clean_page_text


class TestMedicareTextClassifier(unittest.TestCase):
    """Verify classification accuracy across Medicare, Medicare Advantage, and edge cases."""

    def setUp(self):
        self.classifier = MedicareTextClassifier()

    def test_clear_medicare_advantage_website(self):
        text = """
        Compare 2026 Medicare Advantage Plans (Part C) in Your Area.
        Our MAPD HMO and PPO plans include hospital, medical, and prescription drug coverage
        with $0 monthly premiums, Part B giveback benefits, dental, vision, hearing, and OTC flex card.
        Ask about Dual Eligible Special Needs Plans (D-SNP) and C-SNP options.
        Please contact Medicare.gov or 1-800-MEDICARE for all Medicare options.
        """
        res = self.classifier.classify(
            text=text,
            title="Senior Health | 2026 Medicare Advantage Plans",
            headings=["Explore Medicare Advantage Part C Coverage"],
        )
        self.assertEqual(res.label, LABEL_MEDICARE_ADVANTAGE)
        self.assertGreater(res.confidence, 0.7)
        self.assertIn("medicare advantage", res.matched_medicare_advantage_signals)

    def test_clear_medicare_website(self):
        text = """
        Turning 65? Learn how Original Medicare works.
        Original Medicare consists of Part A (hospital insurance) and Part B (medical insurance).
        You can pair Original Medicare with a standardized Medicare Supplement (Medigap) Plan G or Plan N
        and a standalone Part D prescription drug plan (PDP).
        See any doctor nationwide who accepts Medicare with no network restrictions.
        """
        res = self.classifier.classify(
            text=text,
            title="Trusted Advisors | Original Medicare & Medigap Plans",
            headings=["Understanding Medicare Part A, Part B & Supplement Plans"],
        )
        self.assertEqual(res.label, LABEL_MEDICARE)
        self.assertGreater(res.confidence, 0.7)
        self.assertIn("original medicare", res.matched_medicare_signals)

    def test_fuzzy_matching_handles_common_misspellings(self):
        advantage = self.classifier.classify(
            text="Compare our Medicare advantge plans and Part C coverage."
        )
        self.assertEqual(advantage.label, LABEL_MEDICARE_ADVANTAGE)
        self.assertIn("medicare advantage", advantage.matched_medicare_advantage_signals)

        supplement = self.classifier.classify(
            text="We specialize in Medicare supplemnt coverage and Medigap policies."
        )
        self.assertEqual(supplement.label, LABEL_MEDICARE)
        self.assertIn("medicare supplement", supplement.matched_medicare_signals)

    def test_medigap_site_with_contrast_mention_of_medicare_advantage(self):
        text = """
        We specialize in Medicare Supplement Insurance (Medigap) including Plan G, Plan N, and Plan F.
        Unlike Medicare Advantage plans, Medigap lets you visit any doctor that accepts Original Medicare
        without referrals or HMO networks. Pair your coverage with a Part D drug plan.
        We help seniors turning 65 enroll in Medicare Part A and Part B.
        """
        res = self.classifier.classify(
            text=text,
            title="Medigap Specialists | Medicare Supplement Coverage",
            headings=["Why Choose Medicare Supplement Plan G"],
        )
        self.assertEqual(res.label, LABEL_MEDICARE)

    def test_ma_site_with_many_generic_medicare_mentions(self):
        text = """
        Medicare can feel confusing. At AdvantageCare, our licensed Medicare brokers help you compare
        Medicare Advantage plans in your county. Discover Medicare Part C HMO and PPO options with
        all-in-one Medicare coverage, $0 premium plans, and extra dental and vision benefits.
        Contact us for Medicare help today.
        """
        res = self.classifier.classify(
            text=text,
            title="AdvantageCare | Medicare Advantage Specialists",
            headings=["2026 Medicare Advantage & MAPD Plans"],
        )
        self.assertEqual(res.label, LABEL_MEDICARE_ADVANTAGE)

    def test_non_medicare_website(self):
        text = """
        Welcome to Artisan Bakery! We bake fresh sourdough bread, croissants, and pastries every morning.
        Visit our downtown cafe for espresso, sandwiches, and catering services.
        """
        res = self.classifier.classify(
            text=text,
            title="Artisan Bakery & Cafe",
            headings=["Fresh Sourdough Daily"],
        )
        self.assertEqual(res.label, LABEL_NON_MEDICARE)

    def test_empty_text_returns_unclassified(self):
        res = self.classifier.classify(text="   \n  ")
        self.assertEqual(res.label, LABEL_UNCLASSIFIED)
        self.assertEqual(res.confidence, 0.0)
        self.assertEqual(res.text_length, 0)

    def test_multi_page_classification_deduplicates_boilerplate(self):
        pages = [
            {
                "url": "https://example.com/",
                "title": "Home | Medicare Advantage Hub",
                "meta_description": "Compare Part C MAPD plans",
                "headings": ["Medicare Advantage Plans"],
                "text": "Header Nav\nMedicare Advantage Part C Plans\nWe do not offer every plan available in your area. Contact Medicare.gov or 1-800-MEDICARE.",
            },
            {
                "url": "https://example.com/plans",
                "title": "Plans | Medicare Advantage Hub",
                "meta_description": "HMO and PPO MAPD benefits",
                "headings": ["HMO, PPO, and D-SNP Plans"],
                "text": "Header Nav\nExplore HMO and PPO MAPD plans with Part B giveback.\nWe do not offer every plan available in your area. Contact Medicare.gov or 1-800-MEDICARE.",
            },
        ]
        combined_text = SiteCrawler._combine_pages_text(pages)
        res = self.classifier.classify_website_text(combined_text, pages_metadata=pages)
        self.assertEqual(res.label, LABEL_MEDICARE_ADVANTAGE)
        self.assertIn("Explore HMO and PPO MAPD plans", combined_text)


class TestScraperTextCollection(unittest.TestCase):
    """Verify SiteCrawler collects full website text and classifies it."""

    def test_clean_page_text(self):
        raw = "  Hello   world  \n\n\n   Line two\t\there  \n"
        self.assertEqual(clean_page_text(raw), "Hello world\nLine two here")

    def test_crawl_site_collects_text_and_classifies(self):
        async def run_test():
            crawler = SiteCrawler(max_subpages_per_site=1, timeout_seconds=10)

            entry_dom = {
                "hrefs": ["https://examplemedicare.com/medicare-advantage"],
                "mailtoHrefs": ["mailto:info@examplemedicare.com"],
                "jsonLds": [],
                "metaTags": [{"name": "description", "content": "Medicare Advantage Part C plans"}],
                "pageTitle": "Example Senior Insurance | Medicare Advantage",
                "headings": ["Compare Medicare Advantage Plans"],
                "pageText": "We offer 2026 Medicare Advantage Part C HMO and PPO plans with $0 premium.",
            }
            sub_dom = {
                "hrefs": [],
                "mailtoHrefs": [],
                "jsonLds": [],
                "metaTags": [],
                "pageTitle": "Plans | Example Senior Insurance",
                "headings": ["MAPD and D-SNP Plans"],
                "pageText": "Enroll in MAPD and Dual Eligible Special Needs Plans (D-SNP) today.",
            }

            page = MagicMock()
            response = MagicMock()
            response.status = 200
            page.goto = AsyncMock(return_value=response)
            page.title = AsyncMock(side_effect=[entry_dom["pageTitle"], sub_dom["pageTitle"]])
            page.wait_for_timeout = AsyncMock()
            page.content = AsyncMock(return_value="<html></html>")
            page.close = AsyncMock()

            async def eval_side_effect(script):
                if "window.scrollTo" in script:
                    return None
                return entry_dom if eval_side_effect.calls == 0 else sub_dom

            eval_side_effect.calls = 0

            async def eval_wrapper(script):
                res = await eval_side_effect(script)
                if "window.scrollTo" not in script:
                    eval_side_effect.calls += 1
                return res

            page.evaluate = AsyncMock(side_effect=eval_wrapper)

            context = MagicMock()
            context.add_init_script = AsyncMock()
            context.new_page = AsyncMock(return_value=page)
            context.close = AsyncMock()

            browser = MagicMock()
            browser.new_context = AsyncMock(return_value=context)

            target = SiteTarget(
                original_url="https://examplemedicare.com",
                normalized_url="https://examplemedicare.com",
                domain="examplemedicare.com",
            )
            result = await crawler.crawl_site(target, browser)

            self.assertEqual(result["classification"], LABEL_MEDICARE_ADVANTAGE)
            self.assertIn("2026 Medicare Advantage Part C", result["website_text"])
            self.assertIn("Dual Eligible Special Needs Plans", result["website_text"])
            self.assertGreater(result["text_length"], 0)
            self.assertEqual(result["emails"], ["info@examplemedicare.com"])
            self.assertIn("confidence", result["classification_details"])

        asyncio.run(run_test())


if __name__ == "__main__":
    unittest.main()
