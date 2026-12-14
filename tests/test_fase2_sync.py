"""Fase 2 — testes unitarios de ads_common (sem Flask, sem banco, sem rede)."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from ads_common import (
    cpa,
    divergencia,
    join_key_venda,
    parse_google_gaql_row,
    parse_meta_actions,
    parse_meta_insights_row,
    roas,
)

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def load(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return json.load(f)


class TestMetaParse(unittest.TestCase):
    def test_row_com_compra_omni(self):
        row = load("meta_insights_ad.json")
        item = parse_meta_insights_row(row, "825857545712992", "CA 01 - SUBLIMANDO - PARANÁ", "BRL")
        self.assertEqual(item["plataforma"], "meta")
        self.assertEqual(item["data"], "2026-12-12")
        self.assertEqual(item["ad_id"], "120252424329570267")
        self.assertEqual(item["campaign_name"], "CP - CBO - ECOMERCE - TOPO - kit padrinho")
        self.assertAlmostEqual(item["gasto"], 23.25)
        self.assertEqual(item["impressoes"], 1819)
        self.assertEqual(item["cliques"], 40)
        self.assertEqual(item["vendas_meta"], 2)
        self.assertAlmostEqual(item["receita_meta"], 199.90)

    def test_row_sem_compra(self):
        row = load("meta_insights_ad_sem_compra.json")
        item = parse_meta_insights_row(row, "825857545712992", "CA 01 - SUBLIMANDO - PARANÁ", "BRL")
        self.assertEqual(item["vendas_meta"], 0)
        self.assertEqual(item["receita_meta"], 0.0)
        self.assertAlmostEqual(item["gasto"], 20.33)

    def test_actions_nao_duplica(self):
        # omni_purchase + fb_pixel_purchase da mesma venda: conta uma vez.
        # value em actions e contagem, nao receita.
        self.assertEqual(parse_meta_actions([
            {"action_type": "omni_purchase", "value": "2"},
            {"action_type": "offsite_conversion.fb_pixel_purchase", "value": "2"},
        ]), 2)

    def test_row_sem_data_ou_ad(self):
        self.assertIsNone(parse_meta_insights_row({"id": "1"}, "1", "X", "BRL"))
        self.assertIsNone(parse_meta_insights_row({"date_start": "2026-12-12"}, "1", "X", "BRL"))


class TestGoogleParse(unittest.TestCase):
    def test_row_gaql(self):
        row = load("google_gaql_ad.json")
        item = parse_google_gaql_row(row)
        self.assertEqual(item["plataforma"], "google")
        self.assertEqual(item["data"], "2026-12-12")
        self.assertEqual(item["ad_id"], "987654321")
        self.assertEqual(item["campaign_name"], "Sublimando - Search - Natal")
        self.assertAlmostEqual(item["gasto"], 45.67)  # 45.670.000 micros
        self.assertEqual(item["impressoes"], 1200)
        self.assertEqual(item["cliques"], 55)
        self.assertEqual(item["conversoes"], 3)
        self.assertAlmostEqual(item["valor_conversoes"], 299.70)

    def test_row_sem_data_ou_ad(self):
        self.assertIsNone(parse_google_gaql_row({"metrics": {}}))


class TestCalculos(unittest.TestCase):
    def test_roas_e_cpa(self):
        self.assertAlmostEqual(roas(200, 50), 4.0)
        self.assertIsNone(roas(200, 0))
        self.assertIsNone(roas(0, 0))
        self.assertAlmostEqual(cpa(100, 4), 25.0)
        self.assertIsNone(cpa(100, 0))

    def test_divergencia(self):
        self.assertEqual(divergencia(5, 3), 2)
        self.assertEqual(divergencia(2, 5), -3)

    def test_join_keys(self):
        keys = join_key_venda({"ad_id": "120", "utm_content": "120", "utm_campaign": "Campanha X"})
        self.assertIn(("ad_id", "120"), keys)
        self.assertIn(("utm_campaign", "Campanha X"), keys)


if __name__ == "__main__":
    unittest.main()
