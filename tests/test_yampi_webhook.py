"""Testes da fase 1 - webhook Yampi (Sublimando).

So testa yampi_utils.py, que nao importa Flask nem banco.
Nao importa main.py e nao conecta no Neon: o main.py chama
init_db() na importacao, entao testar o app inteiro exige
DATABASE_URL e um banco de teste. Isso fica para a validacao
de integracao (ver docs/fase1-yampi.md).

Rodar:  python3 -m unittest discover -s tests -v
        (a partir da raiz do repo)
"""

import base64
import hashlib
import hmac
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from yampi_utils import (
    extract_utms_yampi,
    map_yampi_status,
    metadata_to_dict,
    parse_yampi_datetime,
    parse_yampi_order,
    verify_yampi_signature,
)

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def load_fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return json.load(f)


class TestParsePaid(unittest.TestCase):
    def test_paid_extraido_completo(self):
        pedido = parse_yampi_order(load_fixture("yampi_order_paid.json"))
        self.assertEqual(pedido["order_id"], "123456789012")
        self.assertEqual(pedido["status"], "pago")
        self.assertTrue(pedido["status_e_financeiro"])
        # Valor em reais, SEM dividir por 100 (exemplo oficial: 199.90)
        self.assertAlmostEqual(pedido["valor"], 199.90)
        self.assertEqual(pedido["produto"], "Produto Exemplo Sublimando")
        self.assertEqual(pedido["cliente_nome"], "Cliente Teste")
        self.assertEqual(pedido["cliente_email"], "teste@exemplo.com")
        self.assertEqual(pedido["utm_source"], "facebook")
        self.assertEqual(pedido["utm_medium"], "cpc")
        self.assertEqual(pedido["utm_campaign"], "sublimando-blackfriday-2026")
        self.assertEqual(pedido["utm_content"], "anuncio-video-01")
        self.assertEqual(pedido["fbclid"], "FBCLID_TESTE_123")
        self.assertIsNotNone(pedido["order_created_at"])
        self.assertEqual(pedido["order_created_at"].year, 2026)

    def test_created_vira_criado(self):
        pedido = parse_yampi_order(load_fixture("yampi_order_created.json"))
        self.assertEqual(pedido["order_id"], "123456789012")
        self.assertEqual(pedido["status"], "criado")
        self.assertTrue(pedido["status_e_financeiro"])
        self.assertAlmostEqual(pedido["valor"], 199.90)

    def test_refused_vira_recusado(self):
        pedido = parse_yampi_order(load_fixture("yampi_order_refused.json"))
        self.assertEqual(pedido["order_id"], "123456789013")
        self.assertEqual(pedido["status"], "recusado")
        self.assertTrue(pedido["status_e_financeiro"])
        self.assertAlmostEqual(pedido["valor"], 89.90)

    def test_refund_hipotetico(self):
        # Caminho NAO CONFIRMADO na documentacao oficial; o teste
        # so garante que, SE a Yampi mandar esse alias, ele vira
        # "reembolsado" e e financeiro.
        pedido = parse_yampi_order(
            load_fixture("yampi_order_status_updated_refund.json")
        )
        self.assertEqual(pedido["status"], "reembolsado")
        self.assertTrue(pedido["status_e_financeiro"])


class TestUtmsEMetadata(unittest.TestCase):
    def test_utm_vem_de_metadata_quando_resource_esta_vazio(self):
        resource = {
            "utm_source": None,
            "utm_campaign": None,
            "metadata": {"data": [
                {"key": "utm_source", "value": "instagram"},
                {"key": "utm_campaign", "value": "campanha-meta"},
                {"key": "utm_content", "value": "criativo-9"},
            ]},
        }
        utms = extract_utms_yampi(resource)
        self.assertEqual(utms["utm_source"], "instagram")
        self.assertEqual(utms["utm_campaign"], "campanha-meta")
        self.assertEqual(utms["utm_content"], "criativo-9")

    def test_ad_id_vem_do_utm_term_no_padrao_novo(self):
        # Padrao novo da Sublimando (16/12/2026): utm_content e o NOME
        # do anuncio e utm_term e o ID. O ad_id sai do utm_term e o
        # nome continua intacto no utm_content.
        resource = {
            "utm_source": "facebook",
            "utm_medium": "cpc",
            "utm_campaign": "CP - CBO - ECOMERCE - TOPO - kit padrinho",
            "utm_content": "kit-padrinho-video-01",
            "utm_term": "120252424329570267",
        }
        utms = extract_utms_yampi(resource)
        self.assertEqual(utms["ad_id"], "120252424329570267")
        self.assertEqual(utms["utm_content"], "kit-padrinho-video-01")
        self.assertEqual(utms["utm_term"], "120252424329570267")

    def test_ad_id_fallback_utm_content_numerico(self):
        # Anuncio antigo, ainda com utm_content={{ad.id}}: o numero
        # continua virando ad_id.
        resource = {
            "utm_content": "120252424329570267",
            "utm_term": "",
        }
        self.assertEqual(
            extract_utms_yampi(resource)["ad_id"], "120252424329570267"
        )

    def test_ad_id_nao_vem_de_nome_nem_de_publico(self):
        # utm_content com nome e utm_term com publico: nenhum dos dois
        # e ID de anuncio, entao ad_id fica vazio.
        resource = {
            "utm_content": "kit-padrinho-video-01",
            "utm_term": "publico-lookalike",
        }
        self.assertEqual(extract_utms_yampi(resource)["ad_id"], "")

    def test_parse_pedido_padrao_novo_traz_ad_id_e_nome(self):
        pedido = parse_yampi_order({
            "event": "order.paid",
            "resource": {
                "number": "999",
                "value_total": 199.90,
                "utm_source": "facebook",
                "utm_medium": "cpc",
                "utm_campaign": "CP - CBO - ECOMERCE - TOPO - kit padrinho",
                "utm_content": "kit-padrinho-video-01",
                "utm_term": "120252424329570267",
                "status": {"data": {"alias": "paid"}},
            },
        })
        self.assertEqual(pedido["ad_id"], "120252424329570267")
        self.assertEqual(pedido["utm_content"], "kit-padrinho-video-01")
        self.assertEqual(pedido["utm_term"], "120252424329570267")

    def test_metadata_dict_e_lista(self):
        self.assertEqual(
            metadata_to_dict({"utm_source": "facebook"}),
            {"utm_source": "facebook"},
        )
        self.assertEqual(
            metadata_to_dict({"data": [{"key": "a", "value": "1"}]}),
            {"a": "1"},
        )
        self.assertEqual(metadata_to_dict(None), {})
        self.assertEqual(metadata_to_dict({"data": []}), {})

    def test_fbclid_ausente_vira_vazio_e_nao_quebra(self):
        # Payload oficial nao traz fbclid. Sem ele, fica vazio.
        pedido = parse_yampi_order(load_fixture("yampi_order_created.json"))
        self.assertEqual(pedido["fbclid"], "")
        self.assertEqual(pedido["ad_id"], "")


class TestStatus(unittest.TestCase):
    def test_status_de_entrega_nao_e_financeiro(self):
        # Pedido enviado depois de pago nao pode deixar de ser pago.
        status, financeiro = map_yampi_status(
            "order.status.updated",
            {"status": {"data": {"alias": "shipped"}}},
        )
        self.assertEqual(status, "enviado")
        self.assertFalse(financeiro)

    def test_status_updated_sem_alias_nao_muda_status(self):
        status, financeiro = map_yampi_status("order.status.updated", {})
        self.assertEqual(status, "atualizado")
        self.assertFalse(financeiro)

    def test_cart_reminder_e_ignorado(self):
        with self.assertRaises(ValueError):
            parse_yampi_order({"event": "cart.reminder", "resource": {}})

    def test_sem_order_id_erro(self):
        with self.assertRaises(ValueError):
            parse_yampi_order({"event": "order.paid", "resource": {}})


class TestAssinatura(unittest.TestCase):
    def test_hmac_base64_valido(self):
        raw = b'{"event":"order.paid"}'
        secret = "segredo-teste"
        sig = base64.b64encode(
            hmac.new(secret.encode(), raw, hashlib.sha256).digest()
        ).decode()
        self.assertTrue(verify_yampi_signature(raw, sig, secret))

    def test_hmac_hex_valido(self):
        raw = b'{"event":"order.paid"}'
        secret = "segredo-teste"
        sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        self.assertTrue(verify_yampi_signature(raw, sig, secret))

    def test_hmac_errado_recusado(self):
        self.assertFalse(
            verify_yampi_signature(b'{"event":"order.paid"}', "assinatura-errada", "segredo-teste")
        )

    def test_sem_segredo_nao_valida(self):
        self.assertFalse(verify_yampi_signature(b"{}", "qualquer", ""))


class TestDatas(unittest.TestCase):
    def test_formato_yampi_com_microssegundos(self):
        dt = parse_yampi_datetime({"date": "2025-01-01 12:00:00.000000"})
        self.assertIsNotNone(dt)
        self.assertEqual((dt.year, dt.month, dt.day), (2025, 1, 1))

    def test_iso_e_none(self):
        self.assertIsNotNone(parse_yampi_datetime("2026-12-13T10:00:00Z"))
        self.assertIsNone(parse_yampi_datetime(None))
        self.assertIsNone(parse_yampi_datetime("data-invalida"))


if __name__ == "__main__":
    unittest.main()
